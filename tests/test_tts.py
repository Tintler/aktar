import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'src'))

import base64
import importlib.util
import io
import itertools
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave
import zipfile

from bridge import Bridge
from tts import Engines, Worker, language_key

PACKAGE_NUMBERS = itertools.count()

REPO = Path(__file__).resolve().parents[1]

FAKE_WORKER = '''
import json, os, time
import numpy as np
from engines.protocol import Engine, serve

class Fake(Engine):
    def load(self, voice, device):
        self.stage('Hazırlanıyor…')
        with open(os.path.join(os.environ['CEVIRGEC_ENGINE_DATA'], 'loaded.txt'), 'w') as f:
            f.write(voice)
        with open(os.path.join(os.environ['CEVIRGEC_ENGINE_DATA'], 'options.json'), 'w', encoding='utf-8') as f:
            json.dump(self.options, f, ensure_ascii=False)
        self.voice = voice
        return {'device': 'cpu', 'voice': voice}

    def say(self, text, speed, rate):
        if text == 'ÇÖK':
            os._exit(3)
        rate = rate or 16000
        return np.full(int(rate * 0.2 / speed), 0.1, np.float32), rate

serve(Fake())
'''


def make_engine(root, engine_id, languages=('tr',), module=True):
    folder = root / 'engines' / engine_id.replace('-', '_')
    folder.mkdir(parents=True)
    (folder / '__init__.py').write_text('', encoding='utf-8')
    (folder / 'worker.py').write_text(FAKE_WORKER, encoding='utf-8')
    manifest = {'id': engine_id, 'name': engine_id.title(), 'version': '1.0', 'protocol': 1, 'entry': 'worker.exe',
                'python_modules': [], 'speed': True,
                'voices': [{'id': f'{language}-voice', 'name': f'{language} ses', 'language': language,
                            'files': [f'voices/{language}.onnx']} for language in languages]}
    if module:
        manifest['module'] = f'engines.{folder.name}.worker'
    (folder / 'motor.json').write_text(json.dumps(manifest), encoding='utf-8')
    return manifest


def wait_for(predicate, timeout=20):
    end = time.time() + timeout
    while not predicate() and time.time() < end:
        time.sleep(0.05)
    return predicate()


class EnginesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'src'
        (self.root / 'engines').mkdir(parents=True)
        shutil.copy(REPO / 'engines' / 'protocol.py', self.root / 'engines' / 'protocol.py')
        (self.root / 'engines' / '__init__.py').write_text('', encoding='utf-8')
        self.app = Path(self.temp.name) / 'app'
        self.app.mkdir()
        self.prefs = {}
        self.events = []
        self.engines = Engines(self.app, self.root / 'engines', emit=lambda e, d: self.events.append((e, dict(d))),
                               prefs=lambda: self.prefs)
        self.addCleanup(self.engines.shutdown)

    def tearDown(self):
        self.engines.shutdown()
        self.temp.cleanup()

    def load(self, language):
        self.engines.load(language)
        self.assertTrue(wait_for(lambda: self.engines.state != 'loading'), self.engines.status())
        return self.engines.status()

    def test_language_key(self):
        self.assertEqual([language_key(v) for v in ('tr', 'en-US', 'en_GB', '', None, 'TR')], ['tr', 'en', 'en', 'tr', 'tr', 'tr'])

    def test_choice_prefers_saved_voice_then_defaults(self):
        make_engine(self.root, 'ema-lightning', ('tr',))
        make_engine(self.root, 'piper', ('tr', 'en'))
        listed = {item['id']: item for item in self.engines.engines()}
        self.assertEqual(listed['piper']['languages'], ['en', 'tr'])
        self.assertEqual(listed['piper']['mode'], 'source')
        self.assertFalse(listed['piper']['voices'][0]['downloaded'])
        self.assertEqual(self.engines.choice('tr'), ('ema-lightning', 'tr-voice'))
        self.assertEqual(self.engines.choice('en-US'), ('piper', 'en-voice'))
        self.assertEqual(self.engines.choice('de'), (None, None))
        self.prefs['voices'] = {'tr': 'piper/tr-voice'}
        self.assertEqual(self.engines.choice('tr'), ('piper', 'tr-voice'))
        self.prefs['voices'] = {'tr': 'gone/voice'}
        self.assertEqual(self.engines.choice('tr'), ('ema-lightning', 'tr-voice'))

    def test_override_voice_for_chat_and_dubbing(self):
        make_engine(self.root, 'ema-lightning', ('tr',))
        make_engine(self.root, 'piper', ('tr', 'en'))
        self.prefs.update(voices={'tr': 'ema-lightning/tr-voice'}, options={'piper/tr-voice': {'tarif': 'kayitli'}})
        override = {'voice': 'piper/tr-voice', 'options': None}
        self.assertEqual(self.engines.choice('tr', override), ('piper', 'tr-voice'))
        self.assertEqual(self.engines._voice_options('piper', 'tr-voice', override), {'tarif': 'kayitli'})
        preset = {'voice': 'piper/tr-voice', 'options': {'tarif': 'onayar'}}
        self.assertEqual(self.engines._voice_options('piper', 'tr-voice', preset), {'tarif': 'onayar'})
        # Kullanilamayan ya da baska dildeki ses: okuyucunun secimi gecerli kalir.
        self.assertEqual(self.engines.choice('tr', {'voice': 'gone/x'}), ('ema-lightning', 'tr-voice'))
        self.assertEqual(self.engines.choice('tr', {'voice': 'piper/en-voice'}), ('ema-lightning', 'tr-voice'))
        # Onbellek anahtari secilen sesle degisir.
        self.assertNotEqual(self.engines._cache_path('abcdef12', 'Merhaba', 1.0, 'tr'),
                            self.engines._cache_path('abcdef12', 'Merhaba', 1.0, 'tr', preset))

    def test_load_say_export_and_switch(self):
        make_engine(self.root, 'ema-lightning', ('tr',))
        make_engine(self.root, 'piper', ('tr', 'en'))
        status = self.load('tr')
        self.assertEqual((status['state'], status['engine'], status['voice']), ('ready', 'ema-lightning', 'tr-voice'))
        self.assertIn(('tts', 'Hazırlanıyor…'), [(e, d['message']) for e, d in self.events if e == 'tts'])
        self.assertEqual((self.app / 'ses-motorlari' / 'ema-lightning' / 'data' / 'loaded.txt').read_text(), 'tr-voice')
        result = self.engines.say('  Merhaba \n dünya. ', 2.0)
        with wave.open(io.BytesIO(base64.b64decode(result['audio']))) as clip:
            self.assertEqual(clip.getframerate(), 48000)
            self.assertAlmostEqual(clip.getnframes() / 48000, 0.1, places=2)
        self.assertEqual(self.engines.say('   ')['audio'], '')
        first = self.engines._worker.process.pid
        self.assertEqual(self.load('tr')['state'], 'ready')                 # same choice reuses the worker
        self.assertEqual(self.engines._worker.process.pid, first)
        status = self.load('en')
        self.assertEqual((status['engine'], status['voice'], status['language']), ('piper', 'en-voice', 'en'))
        self.assertNotEqual(self.engines._worker.process.pid, first)
        path = self.app / 'out.wav'
        progress = []
        self.assertEqual(self.engines.export(['Bir.', ' ', 'İki.'], 1.0, path, lambda d, t: progress.append((d, t)), language='en'), 2)
        self.assertEqual(progress, [(1, 2), (2, 2)])
        with wave.open(str(path)) as clip:
            self.assertEqual(clip.getframerate(), 48000)
            self.assertAlmostEqual(clip.getnframes() / 48000, 2 * (0.2 + 0.35), places=2)
        # Per-sentence silence; a skipped blank sentence takes its own gap with it.
        starts = {}
        self.engines.export(['Bir.', ' ', 'İki.'], 1.0, path, language='en', gaps=[0.5, 9, 0], starts=starts)
        with wave.open(str(path)) as clip:
            self.assertAlmostEqual(clip.getnframes() / 48000, 0.2 + 0.5 + 0.2, places=2)
        self.assertEqual(sorted(starts), [0, 2])                              # F207: cumle baslangiclari
        self.assertEqual(starts[0], 0.0)
        self.assertAlmostEqual(starts[2], 0.7, places=2)
        self.assertEqual(self.load('de')['state'], 'missing')

    def test_voice_options_reach_the_engine_and_reload_it(self):
        make_engine(self.root, 'ema-lightning', ('tr',))
        data = self.app / 'ses-motorlari' / 'ema-lightning' / 'data'
        self.load('tr')
        self.assertEqual(json.loads((data / 'options.json').read_text(encoding='utf-8')), {})
        first = self.engines._worker.process.pid
        self.prefs['options'] = {'ema-lightning/tr-voice': {'description': 'Sakin bir anlatıcı', 'reference': 'C:/ses/kayıt.wav'}}
        self.assertEqual(self.load('tr')['state'], 'ready')                 # changed options load again
        self.assertEqual(json.loads((data / 'options.json').read_text(encoding='utf-8')),
                         {'description': 'Sakin bir anlatıcı', 'reference': 'C:/ses/kayıt.wav'})
        self.assertEqual(self.engines._worker.process.pid, first)           # same engine: no restart

    def test_prepared_sentences_play_from_cache_without_the_engine(self):
        make_engine(self.root, 'ema-lightning', ('tr',))
        book = 'abcdef0123456789'
        self.load('tr')
        first = self.engines.say('Bir cümle.', 1.0, book)
        self.assertFalse(first['cached'])
        self.assertTrue(self.engines.say('Bir cümle.', 1.0, book)['cached'])
        self.assertFalse(self.engines.say('Bir cümle.', 1.5, book)['cached'])      # other speed: other audio
        self.assertEqual(self.engines.cached(book, ['Bir cümle.', 'İki.', ' '], 1.0), 1)
        cancel = threading.Event()
        progress = []

        def step(done, total):
            progress.append(done)
            if done == 2:
                cancel.set()

        self.assertEqual(self.engines.prepare(book, ['Bir cümle.', 'İki.', 'Üç.', 'Dört.'], 1.0, progress=step, cancel=cancel), 2)
        self.assertEqual(self.engines.cached(book, ['Bir cümle.', 'İki.', 'Üç.'], 1.0), 2)
        self.assertEqual(self.engines.plan(book, ['Bir cümle.', ' ', 'Üç.', 'İki.'], 1.0, 'tr', []),
                         [[0, 0, True], [1, 1, False], [2, 2, False], [3, 3, True]])   # F186: no grouping engine
        self.engines.shutdown()                                                   # no engine running now
        replay = self.engines.say('İki.', 1.0, book, cache_only=True)
        self.assertTrue(replay['cached'])
        self.assertEqual(base64.b64decode(replay['audio'])[:4], b'RIFF')
        self.assertEqual(self.engines.say('Eksik.', 1.0, book, cache_only=True), {'cache_miss': True})
        with self.assertRaises(RuntimeError):
            self.engines.say('Üç.', 1.0, book)                                    # not prepared, no engine
        path = self.app / 'bolum.wav'
        self.assertEqual(self.engines.export(['Bir cümle.', 'İki.'], 1.0, path, book=book), 2)
        self.assertTrue(path.exists())
        self.prefs['options'] = {'ema-lightning/tr-voice': {'description': 'başka'}}
        self.assertEqual(self.engines.cached(book, ['Bir cümle.'], 1.0), 0)       # other voice settings
        self.prefs['options'] = {}
        self.assertGreater(self.engines.cache_info()['files'], 0)
        self.assertIsNone(self.engines._cache_path('../kaçak', 'x', 1.0, 'tr'))
        self.assertEqual(self.engines.clear_cache(book)['files'], 0)

    def test_redo_renders_one_group_again_and_keeps_the_old_take(self):
        """F205: yanlis okunan obek yeniden seslendirilir, onceki ses geri getirilebilir; digerleri degismez."""
        make_engine(self.root, 'ema-lightning', ('tr',))
        book = 'abcdef0123456789'
        sentences = ['Bir.', 'İki.', 'Üç.']
        self.load('tr')
        self.engines.prepare(book, sentences, 1.0)
        paths = [self.engines._cache_path(book, s, 1.0, 'tr') for s in sentences]
        paths[1].write_bytes(paths[1].read_bytes() + b'eski')        # the wrongly read take
        others = [paths[0].read_bytes(), paths[2].read_bytes()]
        self.assertFalse(self.engines.has_previous(book, sentences, 1, 1.0))
        result = self.engines.redo(book, sentences, 1, 1.0)
        self.assertEqual((result['start'], result['end'], result['cached'], result['previous']), (1, 1, False, True))
        self.assertFalse(paths[1].read_bytes().endswith(b'eski'))
        previous = paths[1].with_name(paths[1].stem + '.onceki.wav')
        self.assertTrue(previous.read_bytes().endswith(b'eski'))
        self.assertEqual([paths[0].read_bytes(), paths[2].read_bytes()], others)
        self.assertTrue(self.engines.has_previous(book, sentences, 1, 1.0))
        self.assertEqual(self.engines.plan(book, sentences, 1.0, 'tr', []), [[0, 0, True], [1, 1, True], [2, 2, True]])
        self.engines.undo_redo(book, sentences, 1, 1.0)               # back to the old take ...
        self.assertTrue(paths[1].read_bytes().endswith(b'eski'))
        self.engines.undo_redo(book, sentences, 1, 1.0)               # ... and to the new one again
        self.assertTrue(previous.read_bytes().endswith(b'eski'))
        with self.assertRaises(ValueError):
            self.engines.undo_redo(book, sentences, 0, 1.0)            # never re-rendered
        with self.assertRaises(ValueError):
            self.engines.redo(book, sentences, 9, 1.0)
        # A failed render puts the old take back.
        with patch.object(self.engines._worker, 'request', side_effect=RuntimeError('motor düştü')):
            with self.assertRaises(RuntimeError):
                self.engines.redo(book, sentences, 2, 1.0)
        self.assertEqual(paths[2].read_bytes(), others[1])
        self.engines.shutdown()
        with self.assertRaises(RuntimeError):
            self.engines.redo(book, sentences, 0, 1.0)               # needs the engine
        self.assertTrue(paths[0].exists())

    def test_redo_takes_the_whole_group_the_reader_asks_for(self):
        """F205: grup okuyan motorda (Drama 3 TR) tiklanan cumlenin tum obegi birlikte yeniden seslendirilir."""
        manifest = make_engine(self.root, 'ema-lightning', ('tr',))
        manifest.update(group_sentences=True, settings=[{'key': 'max_chars', 'default': 40}])
        (self.root / 'engines' / 'ema_lightning' / 'motor.json').write_text(json.dumps(manifest), encoding='utf-8')
        book = 'abcdef0123456789'
        sentences = ['Bir iki.', 'Üç dört.', 'Beş altı.', 'Yedi.']
        self.load('tr')
        self.engines.prepare(book, sentences, 1.0, breaks=[2])
        self.assertEqual(self.engines.plan(book, sentences, 1.0, 'tr', [2]), [[0, 2, True], [3, 3, True]])
        result = self.engines.redo(book, sentences, 1, 1.0, breaks=[2])
        self.assertEqual((result['start'], result['end'], result['previous']), (0, 2, True))
        self.assertTrue(self.engines.has_previous(book, sentences, 2, 1.0, breaks=[2]))
        self.assertFalse(self.engines.has_previous(book, sentences, 3, 1.0, breaks=[2]))

    def test_worker_crash_is_reported(self):
        make_engine(self.root, 'ema-lightning', ('tr',))
        self.load('tr')
        with self.assertRaises(RuntimeError) as caught:
            self.engines.say('ÇÖK')
        self.assertIn('kapandı', str(caught.exception))
        with self.assertRaises(RuntimeError):
            self.engines.say('Merhaba.')
        self.assertEqual(self.load('tr')['state'], 'ready')                 # loading again restarts it

    def test_runtime_lists_the_warm_engine_and_unload_frees_it(self):
        # F183: sol alttaki panel bellekteki motoru gosterir ve bosaltir.
        make_engine(self.root, 'ema-lightning', ('tr',))
        self.assertIsNone(self.engines.runtime())
        self.load('tr')
        info = self.engines.runtime()
        self.assertEqual((info['engine'], info['name'], info['voice'], info['state'], info['kind']),
                         ('ema-lightning', 'Ema-Lightning', 'tr ses', 'ready', 'process'))
        self.assertEqual(info['pid'], self.engines._worker.process.pid)
        process = self.engines._worker.process
        self.engines._exporting = True
        with self.assertRaises(RuntimeError):
            self.engines.unload()
        self.engines._exporting = False
        self.engines.unload()
        self.assertIsNotNone(process.poll())
        self.assertIsNone(self.engines.runtime())
        self.assertEqual(self.engines.status()['state'], 'idle')
        self.assertEqual(self.load('tr')['state'], 'ready')                 # next read loads it again

    def test_engine_without_runnable_source_is_not_usable(self):
        make_engine(self.root, 'piper', ('en',), module=False)
        self.assertIsNone(self.engines.engines()[0]['mode'])
        self.assertEqual(self.load('en')['state'], 'missing')

    def package(self, engine_id='paket', entry=True, extra=None, protocol=1, top='paket/'):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr(top + 'motor.json', json.dumps({'id': engine_id, 'name': 'Paket', 'version': '2.0',
                                                             'protocol': protocol, 'entry': 'worker.exe',
                                                             'voices': [{'id': 'v', 'name': 'V', 'language': 'tr'}]}))
            if entry:
                archive.writestr(top + 'worker.exe', b'MZ')
                archive.writestr(top + '_internal/lib.dll', b'x' * 10)
            for name, data in (extra or {}).items():
                archive.writestr(name, data)
        # time_ns() Windows'ta art arda cagrilarda ayni olabilir; ayni ad onceki paketi ezerdi.
        path = Path(self.temp.name) / f'{engine_id}-{next(PACKAGE_NUMBERS)}.zip'
        path.write_bytes(buffer.getvalue())
        return path

    def test_install_zip_keeps_data_and_validates(self):
        self.assertEqual(self.engines.install_zip(self.package()), 'paket')
        folder = self.app / 'ses-motorlari' / 'paket'
        self.assertTrue((folder / 'worker.exe').exists() and (folder / '_internal' / 'lib.dll').exists())
        listed = {item['id']: item for item in self.engines.engines()}['paket']
        self.assertEqual((listed['mode'], listed['installed_version'], listed['removable']), ('package', '2.0', True))
        (folder / 'data' / 'voices').mkdir(parents=True)
        (folder / 'data' / 'voices' / 'v.onnx').write_bytes(b'voice')
        self.engines.install_zip(self.package(top=''))                       # reinstall (flat layout)
        self.assertEqual((folder / 'data' / 'voices' / 'v.onnx').read_bytes(), b'voice')
        for bad, message in ((self.package(entry=False), 'eksik'), (self.package(protocol=9), 'uyumlu'),
                             (self.package(engine_id='../kaçak'), 'geçersiz'),
                             (self.package(engine_id='zip', extra={'zip/../../dışarı.txt': b'x'}, top='zip/'), 'güvenli')):
            with self.assertRaises(ValueError) as caught:
                self.engines.install_zip(bad)
            self.assertIn(message, str(caught.exception))
        self.assertFalse((self.app / 'dışarı.txt').exists())
        not_package = Path(self.temp.name) / 'x.zip'
        with zipfile.ZipFile(not_package, 'w') as archive:
            archive.writestr('readme.txt', 'x')
        with self.assertRaises(ValueError):
            self.engines.install_zip(not_package)
        self.engines.remove('paket')
        self.assertFalse(folder.exists())
        with self.assertRaises(ValueError):
            self.engines.remove('paket')

    def test_install_refuses_too_long_paths_and_cleans_up_failures(self):
        with patch('tts.MAX_PATH', 40):
            with self.assertRaises(RuntimeError) as caught:
                self.engines.install_zip(self.package())
        self.assertIn('çok uzun', str(caught.exception))
        self.assertFalse((self.app / 'ses-motorlari' / 'paket').exists())
        with patch('tts.shutil.copyfileobj', side_effect=OSError('disk dolu')):
            with self.assertRaises(OSError):
                self.engines.install_zip(self.package())
        root = self.app / 'ses-motorlari'
        self.assertEqual([p.name for p in root.iterdir()], [])            # no half-extracted staging folder
        self.assertIsNone({item['id']: item for item in self.engines.engines()}.get('paket'))
        self.assertEqual(self.engines._busy, {})


class Dialogs:
    def __init__(self, path):
        self.path = path

    def save_file(self, *_):
        return self.path


class BridgeTtsTests(unittest.TestCase):
    def test_export_runs_in_background(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            (temp / 'src' / 'engines').mkdir(parents=True)
            shutil.copy(REPO / 'engines' / 'protocol.py', temp / 'src' / 'engines' / 'protocol.py')
            (temp / 'src' / 'engines' / '__init__.py').write_text('', encoding='utf-8')
            make_engine(temp / 'src', 'ema-lightning', ('tr',))
            done = threading.Event()
            events = []

            def emit(event, data):
                events.append((event, data))
                if event == 'tts_export' and data.get('finished'):
                    done.set()

            with patch('bridge.APP_DIR', temp), patch('bridge_tts.APP_DIR', temp), patch('bridge_tts.ROOT', temp / 'src'):
                api = Bridge(emit=emit, dialogs=Dialogs(str(temp / 'bolum')))
                self.assertIn('error', api.tts_export('Kitap', ['Bir.'], 1.0))
                api.tts_load('tr')
                self.assertTrue(wait_for(lambda: api.tts_status()['state'] == 'ready'), api.tts_status())
                self.assertIn('audio', api.tts_say('Merhaba.'))
                self.assertTrue(api.tts_export('Kitap: Bölüm/1', ['Bir.', 'İki.'], 1.0)['started'])
                self.assertTrue(done.wait(20))
                self.assertEqual([e['id'] for e in api.tts_engines()], ['ema-lightning'])
                self.assertEqual(api.tts_runtime()['engine']['engine'], 'ema-lightning')
                self.assertEqual(api.tts_unload(), {'engine': None})
                self.assertEqual(api.tts_status()['state'], 'idle')
                api.shutdown()
            finished = [d for e, d in events if e == 'tts_export' and d.get('finished')][0]
            self.assertEqual(finished['count'], 2)
            self.assertTrue(finished['path'].endswith('bolum.wav') and Path(finished['path']).exists())


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('normalizer_tr', 'soundfile', 'torch')),
                     'normalizer-tr / soundfile / torch kurulu değil')
class VoxCpmWorkerTests(unittest.TestCase):
    """engines/voxcpm/worker.py with a stand-in for the 2B-parameter VoxCPM model."""

    def setUp(self):
        import sys
        import types
        import numpy as np
        # Import the real heavy modules before sys.modules is patched: the patch is undone after each test
        # and re-importing torch's C extension in the same process crashes.
        import normalizer_tr, soundfile, torch  # noqa: F401
        self.calls = []
        calls = self.calls

        class FakeVoxCPM:
            loads = []
            cached = True

            def __init__(self, model_id):
                self.tts_model = types.SimpleNamespace(sample_rate=16000, device='cpu')
                self.model_id = model_id

            @classmethod
            def from_pretrained(cls, hf_model_id, **kwargs):
                cls.loads.append((hf_model_id, kwargs))
                if kwargs.get('local_files_only') and not cls.cached:
                    raise FileNotFoundError('not in the local cache')
                return cls(hf_model_id)

            def generate(self, text, **kwargs):
                calls.append((self.model_id, text, kwargs))
                return np.full(16000, 0.1, np.float32)

        self.Fake = FakeVoxCPM
        core = types.ModuleType('voxcpm.core')
        core.VoxCPM = FakeVoxCPM
        package = types.ModuleType('voxcpm')
        package.core = core
        patcher = patch.dict(sys.modules, {'voxcpm': package, 'voxcpm.core': core})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict('os.environ', {'CEVIRGEC_ENGINE_DATA': self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        from engines.voxcpm.worker import VoxCpmEngine
        self.engine = VoxCpmEngine()
        self.engine.out = lambda _message: None

    def test_trendyol_reads_numbers_in_turkish_and_stretches_speed(self):
        self.engine.options = {}
        self.engine.load('trendyol', 'auto')
        self.assertEqual(self.Fake.loads[0][0], 'Trendyol/Trendyol-TTS')
        self.assertFalse(self.Fake.loads[0][1]['optimize'])
        audio, rate = self.engine.say("Saat 14:30'da 15 kişi geldi.", 1.0, 0)
        model, text, kwargs = self.calls[-1]
        self.assertIn('on dört otuzda', text)
        self.assertIn('on beş', text)
        self.assertFalse(kwargs['normalize'])
        self.assertEqual((kwargs['cfg_value'], kwargs['inference_timesteps']), (2.0, 16))
        self.assertEqual((len(audio), rate), (16000, 16000))
        faster, _ = self.engine.say('Merhaba.', 2.0, 0)
        self.assertLess(len(faster), 12000)

    def test_cached_model_loads_without_asking_the_hub(self):
        self.engine.options = {}
        self.engine.load('trendyol', 'auto')
        self.assertEqual(len(self.Fake.loads), 1)
        self.assertTrue(self.Fake.loads[0][1]['local_files_only'])

    def test_missing_model_is_downloaded(self):
        self.Fake.cached = False
        stages = []
        self.engine.out = lambda message: stages.append(message.get('message'))
        self.engine.options = {}
        self.engine.load('trendyol', 'auto')
        self.assertEqual([kwargs.get('local_files_only', False) for _, kwargs in self.Fake.loads], [True, False])
        self.assertTrue(any('indiriliyor' in str(stage) for stage in stages))
        self.assertEqual(self.engine.model.model_id, 'Trendyol/Trendyol-TTS')

    def test_designed_voice_is_made_once_and_reused(self):
        self.engine.options = {'description': 'A calm narrator'}
        self.engine.load('design', 'auto')
        self.assertEqual(self.Fake.loads[-1][0], 'openbmb/VoxCPM2')
        designed = [c for c in self.calls if c[1].startswith('(A calm narrator)')]
        self.assertEqual(len(designed), 1)
        anchor = self.engine.prompt['reference_wav_path']
        self.assertTrue(Path(anchor).exists())
        self.engine.say('Merhaba.', 1.0, 0)
        self.assertEqual(self.calls[-1][2]['prompt_wav_path'], anchor)
        self.assertTrue(self.calls[-1][2]['prompt_text'])
        count = len(self.calls)
        self.engine.load('design', 'auto')                       # same description: anchor reused
        self.assertFalse(any(c[1].startswith('(') for c in self.calls[count:]))
        self.assertEqual(len(self.Fake.loads), 1)                # same base model: not reloaded

    def test_clone_requires_a_recording(self):
        self.engine.options = {}
        with self.assertRaises(RuntimeError) as caught:
            self.engine.load('clone', 'auto')
        self.assertIn('ses kaydı', str(caught.exception))
        recording = Path(self.temp.name) / 'kayıt.wav'
        recording.write_bytes(b'RIFF')
        self.engine.options = {'reference': str(recording), 'reference_text': 'Merhaba dünya.'}
        self.engine.load('clone', 'auto')
        self.engine.say('Selam.', 1.0, 0)
        kwargs = self.calls[-1][2]
        self.assertEqual((kwargs['reference_wav_path'], kwargs['prompt_text']), (str(recording), 'Merhaba dünya.'))


class CastTests(unittest.TestCase):
    """F239: cok sesli okuma -- konusan karakterin sesi ayni motorda degisir, gruplar konusmaci degisiminde bolunur."""

    load = EnginesTests.load
    tearDown = EnginesTests.tearDown

    def setUp(self):
        EnginesTests.setUp(self)
        manifest = make_engine(self.root, 'ema-lightning', ('tr',))
        manifest['voices'].append({'id': 'tr-two', 'name': 'ikinci', 'language': 'tr', 'files': []})
        manifest['group_sentences'] = True
        manifest['settings'] = [{'key': 'max_chars', 'default': 500}]
        (self.root / 'engines' / 'ema_lightning' / 'motor.json').write_text(json.dumps(manifest), encoding='utf-8')
        self.enabled = True
        self.engines._cast = self.cast
        self.book = 'abcdef1234'

    def cast(self, book, text):
        if text is None:
            return self.enabled
        return {'voice': 'ema-lightning/tr-two', 'options': None} if text.startswith('“') else None

    def loaded(self):
        return (self.app / 'ses-motorlari' / 'ema-lightning' / 'data' / 'loaded.txt').read_text()

    def test_character_voice_switches_and_groups_split(self):
        sentences = ['Ali geldi.', 'Kapıyı açtı.', '“Merhaba,” dedi.', 'Sonra oturdu.']
        groups = self.engines.plan(self.book, sentences, 1.0, 'tr', breaks=[])
        self.assertEqual([g[:2] for g in groups], [[0, 1], [2, 2], [3, 3]])
        self.assertEqual(self.load('tr')['voice'], 'tr-voice')
        self.engines.say(sentences[2], 1.0, self.book)
        self.assertEqual(self.loaded(), 'tr-two')
        self.engines.say(sentences[3], 1.0, self.book)
        self.assertEqual(self.loaded(), 'tr-voice')
        self.engines._cast = None   # ayni cumle anlatici sesiyle ayri onbellek kaydi
        self.assertNotEqual(self.engines._cache_path(self.book, sentences[2], 1.0, 'tr'),
                            CastTests._path_with_cast(self, sentences[2]))

    def _path_with_cast(self, text):
        self.engines._cast = self.cast
        return self.engines._cache_path(self.book, text, 1.0, 'tr', self.engines._cast_for(self.book, text, 'tr'))

    def test_prepare_renders_voice_by_voice(self):
        sentences = ['“Bir,” dedi.', 'Anlatı.', '“İki,” dedi.', 'Yine anlatı.']
        self.load('tr')
        order = []
        real = self.engines._ensure_voice

        def ensure(language, override):
            order.append((override or {}).get('voice', 'narrator'))
            return real(language, override)
        with patch.object(self.engines, '_ensure_voice', ensure):
            self.assertEqual(self.engines.prepare(self.book, sentences, 1.0, 'tr', breaks=[0, 1, 2, 3]), 4)
        self.assertEqual(order, ['narrator', 'narrator', 'ema-lightning/tr-two', 'ema-lightning/tr-two'])
        self.assertEqual(self.engines.cached(self.book, sentences, 1.0, 'tr', breaks=[0, 1, 2, 3]), 4)
        # Hazirla'nin 'baska sesler' listesi yalnizca anlatimi sayar (karakter cumleleri her anlaticida ayni)
        self.assertEqual(self.engines.cached(self.book, sentences, 1.0, 'tr', breaks=[0, 1, 2, 3], narration=True), 2)
        self.enabled = False   # kapatinca karakter cumleleri anlatici sesiyle yeniden hazirlanmali
        self.assertEqual(self.engines.cached(self.book, sentences, 1.0, 'tr', breaks=[0, 1, 2, 3]), 2)
