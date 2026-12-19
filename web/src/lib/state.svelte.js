import { call, on } from './api.js';
import { applyTheme } from './theme.js';
import { confirm, notice } from './confirm.svelte.js';

export const app = $state({
  view: 'library',            // 'chat' | 'library' | 'files' | 'translate' | 'books' | 'console' | 'settings' | 'player' | 'document'
  sideCollapsed: false,       // sol menu daraltildi (yalnizca simgeler)
  platform: 'windows',
  themeId: 'system',
  themes: [],
  models: { state: 'probing', names: [], message: '', model: '' },
  log: [],
  review: null,               // ceviri onay penceresi verisi (bridge_translate.review_payload)
  translate: {
    video: null, streams: [], probing: false, series: [], series_slug: '', chapter_glossary: [],
    analysis: '', running: false, paused: false, progress: { done: 0, total: 0 }, job: '', whisper_available: false,
  },
  // Altyazi Cevir sayfasinin gorunum durumu (sekme degisince korunur).
  translateView: { stream: null, analysis: false },
  // Kitap Cevir (bridge_book): acik proje, bolumler, durum ve sayfa gorunumu (sekme degisince korunur).
  books: {
    book: { epub: '', folder: '', project: '', title: '', author: '', cover: null, chars: 0, output: '' },
    chapters: [], analysis: '', log: [], review: null,
    status: { runtime: 'idle', phase: 'Başlatılmadı', current: '', last_saved: '', progress: { done: 0, total: 0, percent: 0 } },
    tab: 'preview', selected: null, preAnalysis: false,
  },
  // Okuma (bridge_reader): kitaplik, acik kitap ve okuyucu gorunumu (ui.json 'reader').
  shelf: [],
  reading: { book: null, section: 0, offset: 0, percent: 0 },
  reader: { size: 19, font: 'serif', leading: 1.75, width: 680, paper: 'theme' },
  bookChat: null,             // F146: okuyucudaki kitap sohbeti {book, chat} (bridge_reader.reader_chat_open)
  // PDF'den kitap (bridge_pdf): acik pencere ve calisan is (pencere kapansa da is surer).
  pdfImport: null,            // {open, info, title, author, target, running, progress, result}
  setup: false,               // F154: bilesen denetimi penceresi acik
  version: '',                // F155: uygulama surumu (src/version.py)
  pdfReview: null,            // gozden gecirme: {path, target, summary} (bridge_pdf.pdf_review)
  pdfProofread: null,         // F246: gozden gecirmede calisan LLM OCR duzeltme {path, done, total, seq}
  epubEditor: null,           // F248: mevcut EPUB duzenleyici {path, target, summary, revision} (bridge_epub.epub_edit_open)
  epubProofread: null,        // F250: EPUB duzenleyicide calisan LLM metin duzeltme {path, title, done, total, current}
  settingsTab: 'models',      // Ayarlar sayfasinin acik kategorisi (ui.json 'settings_tab')
  // Sesli okuma (bridge_tts): motor durumu, kurulu motorlar, hazirlama/kayit ilerlemesi, tercihler (ui.json 'tts').
  tts: { state: 'idle', message: '', device: null, exporting: false },
  engines: [],
  ttsPrepare: null,           // {book, done, total}: cumleler hazirlanirken
  ttsExport: null,
  ttsAudiobook: null,         // F141: {book, title, done, total, chapter, chapters}: sesli kitap kaydedilirken
  emotionJob: null,           // F170: {book, title, done, total, reading}: kitabin duygu etiketleri olusturulurken
  emotionBooks: [],           // F170: etiketli surumu olan kitaplar (tts_emotions_books)
  emotionPartials: {},        // F238: yarim kalan etiketlemeler {kitap: {done, total}} (tts_emotions_partials)
  // F239 cok sesli sesli kitap (deneysel): suren karakter atamasi {book, title, done, total, reading}, atamasi olan
  // kitaplar, yarim kalanlar ve acik 'Karakter sesleri' penceresi {book, title, language} (CastModal.svelte).
  castJob: null,
  castBooks: [],
  castPartials: {},
  castModal: null,
  // F197 kitap gorselleri: suren is {book, title, stage: 'plan'|'generate', done, total, current, reading},
  // plani olan kitaplar {kitap: {complete, scenes, images}} ve acik pencere {book} (BookArt.svelte).
  artJob: null,
  artBooks: {},
  artModal: null,
  // F178 Metinden ses: yazilan metin, cikti adi, suren kayit {done, total, loading} ve son kaydedilen dosya {path, url, duration}.
  speech: { text: '', name: '', job: null, last: null },
  // F194 Oyun Cevirisi: canli durum (bridge_game._game_status; 'game' olayiyla gelir).
  game: { status: { running: false, overlay: true, error: '', recent: [], info: {}, capture_safe: true } },
  ttsPrefs: { device: 'auto', speed: 1, voices: {}, options: {} },
  // Komut satirindan ya da baska sayfadan acilmak uzere bekleyen video (Translate acilinca alir).
  pendingVideo: null,
  library: { collections: [], slug: '', title: '', folders: [], rows: [], meta: '', scanning: false, queue: null, kinds: {} },
  // Kutuphane gorunum durumu: secili satirlar (anahtar), tur filtresi, arama, sohbet paneli.
  // home: Kutuphane ana sayfasi (tum koleksiyonlar); bir koleksiyon acilinca false.
  libraryView: { selected: [], kind: '', query: '', search: null, sort: '', chatOpen: true, chatWide: false, scope: 'all', home: true, preparing: false },
  chat: null,                 // bridge_library.chat_state
  prepare: null,              // 'Hepsini hazirla' penceresi: plan bilgisi + sayimlar
  player: null,               // bridge_player._player_state (acik video)
  playerSeek: null,           // {time, play, n}: oynaticiya gidecegi an (atif, arama sonucu)
  dubEditor: false,           // F175: oynaticida dublaj duzenleyicisi acik (yan sohbet paneli gizlenir)
  playerPositions: {},        // video yolu -> son konum (sayfadan cikip donunce)
  document: null,             // bridge_document.doc_open (acik belge)
  docSeek: null,              // {page}: belge goruntuleyicinin gidecegi sayfa
  fileOrigin: 'library',      // acik video/belge nereden acildi: 'library' | 'files' (menude vurgu)
  files: [],                  // Dosya incele: son incelenen dosyalar
  prefs: {},                  // ui.json (arayuz tercihleri; ses duzeyi gibi kalici degerler)
  busy: '',                   // dolu iken tum pencereyi kaplayan bekleme katmani (video/belge aciliyor)
  assistant: null,            // genel sohbet: acik sohbetin durumu (bridge_assistant)
  conversations: [],          // genel sohbet listesi [{id, title, updated}]
  think: false,               // sohbetlerde dusunme (reasoning) acik mi (F99; ui.json'da kalir)
});

// Kalici arayuz tercihi: ui.json'a yazilir. pywebview'in tarayici deposu (localStorage) uygulama
// kapaninca silindigi icin hatirlanmasi gereken her secim buradan kaydedilir (F130).
export function savePref(values) {
  Object.assign(app.prefs, values);
  return call('save_ui_prefs', $state.snapshot(values));
}

export function setThink(value) {
  app.think = !!value;
  savePref({ think: app.think });
}

const VIEWS = ['chat', 'library', 'files', 'translate', 'books', 'reading', 'speech', 'game', 'subscriptions', 'console'];

// F189: focus_* tam ekran okumanin yazi boyutu, renkleri ve gecisi.
export const READER_DEFAULTS = { size: 19, font: 'serif', leading: 1.75, width: 680, paper: 'theme',
  focus_size: 44, focus_colors: 'paper', focus_motion: 'slide', focus_art: 'plain', focus_band: 0.85 };

// EPUB'u kitapliga ekleyip Okuma sayfasinda acar (Kitap Cevir'in urettigi Turkce EPUB icin).
export async function openInReader(path) {
  const result = await act('shelf_add', [path]);
  if (!result?.added?.length) return;
  app.shelf = result.books;
  const data = await act('reader_open', result.added[0]);
  if (!data) return;
  app.reading = { book: data, section: data.position.section, offset: data.position.offset, percent: data.percent };
  go('reading');
}

export function saveReaderPrefs() {
  savePref({ reader: $state.snapshot(app.reader) });
}

export function saveTtsPrefs() {
  return savePref({ tts: $state.snapshot(app.ttsPrefs) });
}

export const toasts = $state([]);

let toastId = 0;

export function toast(message, kind = 'info') {
  const id = ++toastId;
  toasts.push({ id, message, kind });
  setTimeout(() => dismissToast(id), kind === 'error' || kind === 'warning' ? 8000 : 4500);
}

// Svelte vekilleri yuzunden indexOf calismaz; kimlikle bulunur.
export function dismissToast(id) {
  const index = toasts.findIndex((t) => t.id === id);
  if (index >= 0) toasts.splice(index, 1);
}

const LOG_LIMIT = 5000;

export function clearLog() {
  app.log.splice(0);
}

export function log(line) {
  app.log.push(line);
  if (app.log.length > LOG_LIMIT) app.log.splice(0, app.log.length - LOG_LIMIT);
}

export async function refreshArtBooks() {
  const books = await call('art_books').catch(() => null);
  if (books && typeof books === 'object' && !books.error) app.artBooks = books;
}

export async function refreshCastBooks() {
  const result = await call('tts_cast_books').catch(() => null);
  if (Array.isArray(result?.books)) { app.castBooks = result.books; app.castPartials = result.partials ?? {}; }
}

export async function refreshEmotionBooks() {
  const [books, partials] = await Promise.all([call('tts_emotions_books').catch(() => null),
    call('tts_emotions_partials').catch(() => null)]);
  if (Array.isArray(books)) app.emotionBooks = books;
  if (partials && typeof partials === 'object' && !partials.error) app.emotionPartials = partials;
}

// F238: model ya da baglanti degisince model sunucusunu kullanan isler durur; once kullaniciya sorulur.
export const MODEL_KEYS = ['provider', 'base_url', 'model', 'qa_model', 'vision_model', 'ocr_model', 'embedding_model'];
export async function confirmModelChange() {
  const jobs = await call('llm_jobs').catch(() => null);
  if (!Array.isArray(jobs) || !jobs.length) return true;
  const resumable = jobs.filter((job) => job.resume).map((job) => job.label);
  return confirm({
    title: 'Devam eden iş iptal edilecek',
    message: `Model değiştirilirse devam eden ${jobs.length > 1 ? 'işler' : 'iş'} iptal edilecektir.`
      + (resumable.length ? ` ${resumable.join(', ')} daha sonra kaldığı yerden sürdürülebilir.` : ''),
    list: jobs.map((job) => job.label),
    ok: 'Değiştir ve iptal et', cancel: 'Vazgeç', danger: true,
  });
}

// Arka uc metodunu cagirir; {error} sonucunu bildirime cevirir ve null dondurur.
export async function act(method, ...args) {
  try {
    const result = await call(method, ...args);
    if (result && typeof result === 'object' && !Array.isArray(result) && 'error' in result) {
      toast(result.error, 'error');
      return null;
    }
    return result;
  } catch (error) {
    toast(String(error?.message ?? error), 'error');
    return null;
  }
}

export function setTranslate(state) {
  if (!state) return;
  Object.assign(app.translate, state);
  const selected = app.translateView.stream;
  if (selected !== null && !app.translate.streams.some((s) => s.index === selected)) app.translateView.stream = null;
  if (app.translateView.stream === null) {
    // Tek desteklenen akis varsa onu isaretle.
    const supported = app.translate.streams.filter((s) => s.supported);
    if (supported.length === 1) app.translateView.stream = supported[0].index;
  }
}

export function setTheme(id, save = true) {
  app.themeId = id;
  applyTheme(id, app.themes);
  if (save) call('save_ui_prefs', { theme: id });
}

export async function reloadThemes() {
  const list = await call('list_themes');
  if (Array.isArray(list)) app.themes = list;
  applyTheme(app.themeId, app.themes);
}

export function applyBookSnapshot(snapshot) {
  if (!snapshot) return;
  const b = app.books;
  b.book = snapshot.book;
  b.chapters = snapshot.chapters;
  b.status = snapshot.status;
  b.analysis = snapshot.analysis;
}

function bookLog(line) {
  const lines = app.books.log;
  lines.push(line);
  if (lines.length > LOG_LIMIT) lines.splice(0, lines.length - LOG_LIMIT);
}

// Pencereye birakilan dosyalari acik sayfaya gore yonlendiren isleyiciler.
const dropHandlers = {};
export function onDrop(view, fn) {
  dropHandlers[view] = fn;
}

export async function init() {
  on('log', ({ line }) => log(line));
  on('toast', ({ message, kind }) => toast(message, kind));
  on('models', (data) => (app.models = { names: [], message: '', ...data }));
  on('translate', (state) => setTranslate(state));
  on('progress', (progress) => (app.translate.progress = progress));
  on('analysis', ({ text }) => (app.translate.analysis = text));
  on('review', (data) => (app.review = data));
  on('finished', ({ output, name, error, cancelled }) => {
    app.review = null;
    if (error) {
      if (!cancelled) notice('Çeviri durdu', error);
      return;
    }
    notice('Çeviri tamamlandı', 'Çeviri başarıyla tamamlandı.\nÇıktı: ' + name);
  });
  on('subtitle_ready', ({ name, error, cancelled }) => {
    if (error) {
      if (!cancelled) notice('Altyazı oluşturulamadı', error);
      return;
    }
    app.translateView.stream = 'whisper';
    toast('Altyazı oluşturuldu: ' + name + ' · Çevirmek için Çevir\'e basın.', 'ok');
  });
  // Kitap Cevir (bridge_book): gunluk hem sayfanin kendi sekmesine hem Konsol'a gider.
  on('book_log', ({ line, last_saved }) => {
    bookLog(line);
    log(line);
    app.books.status.last_saved = last_saved;
  });
  on('book_status', (status) => (app.books.status = status));
  on('book_chapters', ({ chapters }) => (app.books.chapters = chapters));
  on('book_analysis', ({ text }) => (app.books.analysis = text));
  on('book_review', (data) => (app.books.review = data));
  on('book_finished', ({ outcome, message, snapshot }) => {
    applyBookSnapshot(snapshot);
    app.books.review = null;
    if (outcome === 'failed') {
      notice('Kitap çevirisi durdu', message + '\nAyrıntılar Kitap Çevir sayfasının Günlük sekmesinde.');
      app.books.tab = 'console';
    } else toast(message, outcome === 'done' ? 'ok' : 'info');
  });
  on('shelf', ({ books, added, errors }) => {
    app.shelf = books;
    if (added?.length) toast(added.length === 1 ? 'Kitap kitaplığa eklendi.' : `${added.length} kitap kitaplığa eklendi.`, 'ok');
    for (const message of errors ?? []) toast(message, 'error');
  });
  on('game', (status) => (app.game.status = status));
  on('tts', (status) => {
    app.tts = status;
    // Yuklenirken bir ses inmis olabilir: "indirildi" isaretleri yenilenir.
    if (status.state === 'ready') call('tts_engines').then((list) => { if (Array.isArray(list)) app.engines = list; });
  });
  on('tts_prepare', (data) => {
    if (!data.finished) { app.ttsPrepare = { book: data.book, done: data.done, total: data.total }; return; }
    app.ttsPrepare = null;
    if (data.error) toast('Hazırlama durdu: ' + data.error, 'error');
    else if (data.cancelled) toast(`Hazırlama durduruldu (${data.done} cümle hazır).`);
    else toast(`Ses hazırlandı (${data.done} cümle).`, 'ok');
  });
  on('tts_export', (data) => {
    if (!data.finished) { app.ttsExport = data; return; }
    app.ttsExport = null;
    if (data.error) toast('Ses kaydedilemedi: ' + data.error, 'error');
    else toast(`Ses kaydedildi (${data.count} cümle): ${data.path}`, 'ok');
  });
  on('tts_speech', (data) => {
    if (!data.finished) { app.speech.job = { total: app.speech.job?.total ?? 0, ...data }; return; }
    app.speech.job = null;
    if (data.error) toast('Ses kaydedilemedi: ' + data.error, 'error');
    else if (data.cancelled) toast('Ses kaydı durduruldu.');
    else { app.speech.last = { path: data.path, url: data.url, duration: data.duration }; toast('Ses kaydedildi: ' + data.path, 'ok'); }
  });
  // F170: kitabin duygu etiketleri (kitapliktan, butun kitap icin).
  on('tts_emotions', (data) => {
    if (!data.finished) { app.emotionJob = { book: data.book, title: data.title, done: data.done, total: data.total }; return; }
    app.emotionJob = null;
    refreshEmotionBooks();
    if (data.error) toast('Duygu etiketleri oluşturulamadı: ' + data.error, 'error');
    else if (data.cancelled) toast(data.resumable === false ? 'Duygu etiketleme durduruldu.'
      : 'Duygu etiketleme durduruldu. Kitaplıkta sağ tıklayıp kaldığı yerden sürdürebilirsiniz.');
    else toast(`Duygu etiketleri hazır: ${data.title || 'kitap'} · ${data.info?.tagged ?? 0} konuşma etiketlendi.`, 'ok');
  });
  // F239: karakter atamasi (kitapliktan, butun kitap icin).
  on('tts_cast', (data) => {
    if (!data.finished) { app.castJob = { book: data.book, title: data.title, done: data.done, total: data.total }; return; }
    app.castJob = null;
    refreshCastBooks();
    if (data.error) toast('Karakter ataması yapılamadı: ' + data.error, 'error');
    else if (data.cancelled) toast('Karakter ataması durduruldu. Kitaplıkta sağ tıklayıp kaldığı yerden sürdürebilirsiniz.');
    else {
      toast(`Karakterler atandı: ${data.title || 'kitap'} · ${data.info?.assigned ?? 0}/${data.info?.speech ?? 0} konuşma, ` +
        `${data.info?.characters?.length ?? 0} karakter. Şimdi karakterlere ses seçin.`, 'ok');
      const book = app.shelf.find((b) => b.id === data.book);
      app.castModal = { book: data.book, title: data.title, language: book?.language || 'tr' };
    }
  });
  // F197: kitap gorselleri (plan ya da uretim); acik pencere ayrica dinler (sahne gorseli geldikce).
  on('art', (data) => {
    if (!data.finished) {
      app.artJob = { book: data.book, title: data.title, stage: data.stage, done: data.done ?? 0, total: data.total ?? 0,
        current: data.current ?? app.artJob?.current ?? '' };
      return;
    }
    app.artJob = null;
    refreshArtBooks();
    const what = data.stage === 'plan' ? 'Görsel planı' : 'Görsel üretimi';
    if (data.error) toast(`${what}: ${data.error}`, 'error');
    else if (data.cancelled) toast(`${what} durduruldu${data.stage === 'plan' ? '; yeniden başlatınca kaldığı yerden sürer' : ''}.`);
    else if (data.stage === 'plan') {
      const failed = data.summary?.failed ? ` ${data.summary.failed} parça okunamadı; pencerede "Yeniden dene" ile tekrar sorulur.` : '';
      toast(`Görsel planı hazır: ${data.title || 'kitap'} · ${data.summary?.scenes ?? 0} sahne. Kitaplıkta kitaba sağ tıklayıp ` +
        '"Kitap görselleri" ile gözden geçirip üretebilirsiniz.' + failed, failed ? 'error' : 'ok');
    } else if (data.failed) {
      toast(`Görseller: ${data.done ?? 0} görsel üretildi, ${data.failed} görsel üretilemedi (hata kartta; "Eksikleri üret" yeniden dener).`, 'error');
    } else toast(`Görseller hazır: ${data.title || 'kitap'} · ${data.done ?? 0} görsel.`, 'ok');
  });
  // F141: sesli kitap kaydi (okuyucu); bitince dosya/klasor gosterilir.
  on('tts_audiobook', async (data) => {
    // F207: mp4'te ses bitince yalnizca {video: 0..1} gelir; bolum sayaclari korunur.
    if (!data.finished) { app.ttsAudiobook = { ...(app.ttsAudiobook ?? {}), ...data, reading: false }; return; }
    app.ttsAudiobook = null;
    if (data.tts) app.ttsPrefs = { ...app.ttsPrefs, ...data.tts };   // F208: kayit icin degisen ses geri doner
    if (data.cancelled) { toast('Sesli kitap kaydı durduruldu; biten bölümler saklandı, yeniden başlatınca kaldığı yerden sürer.'); return; }
    if (data.error) { toast('Sesli kitap kaydedilemedi: ' + data.error, 'error'); return; }
    const where = data.format === 'mp3' ? 'Klasör' : 'Dosya';
    if (await confirm({ title: data.format === 'mp4' ? 'Sesli kitap videosu hazır' : 'Sesli kitap hazır', message: `${data.title} · ${data.chapters} bölüm\n${where}: ${data.output}`, ok: 'Konumu aç', cancel: 'Kapat' })) {
      act('reveal', data.output);
    }
  });
  on('tts_engines', ({ engines, done, error }) => {
    app.engines = engines;
    if (done) toast(done, 'ok');
    if (error) toast(error, 'error');
  });
  on('pdf_progress', (data) => {
    if (app.pdfImport && app.pdfImport.info.path === data.path) { app.pdfImport.running = true; app.pdfImport.progress = data; }
  });
  on('pdf_done', (data) => {
    const job = app.pdfImport;
    if (!job || job.info.path !== data.path) return;
    job.running = false;
    if (data.cancelled) { app.pdfImport = null; toast('PDF okuma durduruldu; okunan sayfalar saklandı.'); return; }
    job.result = { target: job.target, ...data };
    job.open = true;          // pencere kapatilmissa sonucla yeniden acilir
  });
  on('pdf_proofread', (data) => {
    if (data.finished) {
      app.pdfProofread = null;
      if (app.pdfReview && app.pdfReview.path === data.path && data.summary) {
        app.pdfReview = { ...app.pdfReview, summary: data.summary, revision: (app.pdfReview.revision || 0) + 1 };
      }
      if (data.cancelled) {
        toast('OCR düzeltme durduruldu; tamamlanan sayfalar saklandı.');
      } else if (data.error) {
        toast(data.error, 'error');
      } else {
        const fixes = data.proofread?.fixes ?? 0;
        const pages = data.proofread?.fixed_pages?.length ?? 0;
        toast(fixes ? `OCR düzeltme bitti: ${fixes} düzeltme (${pages} sayfa).` : 'OCR düzeltme bitti; yeni hata bulunmadı.', 'ok');
      }
      return;
    }
    app.pdfProofread = { path: data.path, done: data.done ?? 0, total: data.total ?? 0 };
  });
  on('epub_proofread', (data) => {
    if (data.finished) {
      app.epubProofread = null;
      if (app.epubEditor && app.epubEditor.path === data.path && data.summary) {
        app.epubEditor = { ...app.epubEditor, summary: data.summary, revision: (app.epubEditor.revision || 0) + 1 };
      }
      if (data.cancelled) {
        toast('EPUB metin düzeltme durduruldu; tamamlanan bölümler saklandı.');
      } else if (data.error) {
        toast(data.error, 'error');
      } else {
        const fixes = data.proofread?.fixes ?? 0;
        const sections = data.proofread?.fixed_sections?.length ?? 0;
        toast(fixes ? `EPUB metin düzeltme bitti: ${fixes} düzeltme (${sections} bölüm). Kaydet ile uygulayın.` : 'EPUB metin düzeltme bitti; bariz hata bulunmadı.', 'ok');
      }
      return;
    }
    app.epubProofread = { path: data.path, title: data.title || '', done: data.done ?? 0, total: data.total ?? 0, current: data.current || '' };
  });
  on('library', (state) => setLibrary(state));
  on('row', ({ row, meta }) => {
    const index = app.library.rows.findIndex((r) => r.key === row.key);
    if (index >= 0) app.library.rows[index] = row;
    app.library.meta = meta;
  });
  on('row_status', ({ key, text, tone }) => {
    const row = app.library.rows.find((r) => r.key === key);
    if (row) { row.busy_text = text; row.busy_tone = tone; }
  });
  on('queue', ({ queue, message, failed }) => {
    app.library.queue = queue;
    if (!queue) {
      for (const row of app.library.rows) delete row.busy_text;
      if (message) {
        if (failed) notice('Toplu hazırlık', message + ' Ayrıntılar Konsol sayfasında.');
        else toast(message, 'ok');
      }
    }
  });
  on('prepare', (data) => {
    if (app.prepare) Object.assign(app.prepare, data);
  });
  on('chat', ({ slug }) => {
    if (slug === app.library.slug) refreshChat();
  });
  on('document', ({ path, chat }) => {
    if (app.document?.path === path) app.document.chat = chat;
  });
  on('reader_chat', ({ book, chat }) => {
    // Kitap, reader_chat_open cevabi gelmeden hazirlanmis olabilir: olay o zaman da saklanir (at: ne zaman geldi).
    if (!app.bookChat || app.bookChat.book === book) app.bookChat = { book, chat, at: Date.now() };
  });
  on('player', (state) => {
    if (state && app.player?.path === state.path) app.player = state;
  });
  on('dropped', ({ paths }) => {
    const handler = dropHandlers[app.view] ?? dropHandlers.library;
    handler?.(paths);
  });
  on('assistant_stream', ({ id, text, thinking }) => {
    if (app.assistant?.id === id) { app.assistant.stream = text; app.assistant.thinking = thinking; }
  });
  on('assistant', async ({ id }) => {
    if (app.assistant?.id === id) app.assistant = await call('assistant_state');
    else if (app.assistant) app.assistant.locked = false;
    refreshConversations();
  });
  on('confirm_close', async ({ reason }) => {
    const ok = await confirm({
      title: 'Aktar kapatılsın mı?',
      message: reason + ' Kapatırsanız iş durdurulur; kaydedilen kısım bir sonraki sefere kalır.',
      ok: 'Kapat', danger: true,
    });
    if (ok) call('confirm_close');
  });

  const start = await call('startup');
  app.platform = start.platform;
  app.version = start.version ?? '';
  app.themes = start.themes;
  setTheme(start.prefs?.theme ?? 'system', false);
  if (start.prefs?.view && VIEWS.includes(start.prefs.view)) app.view = start.prefs.view;
  app.sideCollapsed = !!start.prefs?.sidebar_collapsed;
  app.prefs = start.prefs ?? {};
  app.think = !!app.prefs.think;
  app.books.preAnalysis = !!app.prefs.book_pre_analysis;
  app.reader = { ...READER_DEFAULTS, ...(app.prefs.reader ?? {}) };
  if (app.prefs.settings_tab) app.settingsTab = app.prefs.settings_tab;
  app.ttsPrefs = { device: 'auto', speed: 1, voices: {}, options: {}, ...(app.prefs.tts ?? {}) };
  app.models = { names: [], message: '', ...start.models };
  setTranslate(start.translate);
  setLibrary(start.library);
  applyBookSnapshot(start.books);
  call('shelf_list').then((books) => { if (Array.isArray(books)) app.shelf = books; });
  refreshEmotionBooks();
  refreshCastBooks();
  refreshArtBooks();
  call('tts_status').then((status) => { if (status?.state) app.tts = status; });
  call('refresh_models');
  if (!app.prefs.setup_seen) app.setup = true;   // F154: ilk acilista bilesen denetimi
  // Komut satirindan ("Birlikte ac") gelen video Altyazi Cevir'de acilir.
  if (start.open?.length) openInTranslate(start.open[0]);
}

export function setLibrary(state) {
  if (!state) return;
  const changed = state.slug !== app.library.slug;
  Object.assign(app.library, state);
  const view = app.libraryView;
  if (changed) {
    view.selected = [];
    view.query = '';
    view.search = null;
    view.kind = '';
  } else {
    const keys = new Set(state.rows.map((r) => r.key));
    view.selected = view.selected.filter((k) => keys.has(k));
    if (view.query) runSearch();
  }
  refreshChat();
}

let searchSeq = 0;
export async function runSearch() {
  const seq = ++searchSeq;
  const query = app.libraryView.query.trim();
  const result = query ? await call('library_search', query) : null;
  if (seq === searchSeq) app.libraryView.search = result;
}

export async function refreshChat() {
  if (!app.library.slug) { app.chat = null; return; }
  const view = app.libraryView;
  const selected = view.scope === 'selected' ? selectedPaths() : null;
  app.chat = await call('chat_state', selected);
}

export function selectedPaths() {
  const keys = new Set(app.libraryView.selected);
  return app.library.rows.filter((r) => keys.has(r.key)).map((r) => r.path);
}

// Oynaticida acilan dosyalar: video ve ses (F181; media.py MEDIA_EXTENSIONS ile ayni).
export const VIDEO_EXTS = ['.mkv', '.mp4', '.m4v', '.avi', '.mov', '.webm', '.ts', '.wmv', '.flv'];
export const AUDIO_EXTS = ['.mp3', '.m4a', '.aac', '.wav', '.flac', '.ogg', '.opus', '.wma', '.mka'];
export const isAudio = (path) => AUDIO_EXTS.some((ext) => String(path).toLowerCase().endsWith(ext));
export const isMedia =(path) => [...VIDEO_EXTS, ...AUDIO_EXTS].some((ext) => String(path).toLowerCase().endsWith(ext));
let seekId = 0;

export function seekPlayer(time, play = true) {
  app.playerSeek = { time: Number(time) || 0, play, n: ++seekId };
}

// Dosyayi acar: video oynatici + soru sor, belge goruntuleyici. `at`: saniye ya da sayfa.
// `origin`: 'files' ise Dosya incele sayfasindan acildi (menude o vurgulanir).
export async function openFile(row, at = null, origin = 'library') {
  if (row.missing) return toast('Dosya bulunamadı: ' + row.path, 'error');
  if (app.busy) return;   // acilis surerken ikinci tiklama yok sayilir
  app.fileOrigin = origin;
  if (!isMedia(row.path)) {
    if (app.document?.path !== row.path) {
      app.busy = 'Belge açılıyor…';
      const state = await act('doc_open', row.path).finally(() => (app.busy = ''));
      if (!state) return;
      app.document = state;
    }
    app.view = 'document';
    if (at !== null && at !== undefined) app.docSeek = { page: Math.round(Number(at)) || 1 };
    return;
  }
  if (app.player?.path !== row.path) {
    app.busy = 'Video açılıyor…';
    const state = await act('player_open', row.path).finally(() => (app.busy = ''));
    if (!state) return;
    app.player = state;
  }
  app.view = 'player';
  if (at !== null && at !== undefined) seekPlayer(at, true);
}

export function openInTranslate(path) {
  app.pendingVideo = path;
  app.view = 'translate';
}

// PDF'den kitap penceresini acar (target: 'reading' | 'books').
export async function openPdfImport(path = null, target = 'reading') {
  if (app.pdfImport?.running) { app.pdfImport.open = true; return; }
  const info = await act('pdf_info', path);
  if (!info) return;
  app.pdfImport = { open: true, info, title: info.title, author: info.author, target,
                    proofread: false, proofreadModel: info.llm?.model || '', ignoreTextLayer: false,
                    running: false, progress: null, result: null };
}

export function closePdfImport() {
  if (!app.pdfImport) return;
  if (app.pdfImport.running) app.pdfImport.open = false;
  else app.pdfImport = null;
}

// Bitmis isin kitabini acar: Okuma'da okuyucu ya da Kitap Cevir'de proje.
export async function finishPdfImport() {
  const result = app.pdfImport?.result;
  app.pdfImport = null;
  await openPdfResult(result);
}

// PDF'nin gozden gecirme ekranini acar (sayfalar okunmus olmali).
export async function openPdfReview(path, target = 'reading') {
  app.busy = 'Kitap hazırlanıyor…';
  const summary = await act('pdf_review', path).finally(() => (app.busy = ''));
  if (!summary) return;
  app.pdfImport = null;
  app.epubEditor = null;
  app.pdfReview = { path: summary.path || path, target, summary };
  app.view = 'pdfreview';
}

export function closePdfReview() {
  const target = app.pdfReview?.target || 'reading';
  app.pdfReview = null;
  go(target === 'books' ? 'books' : 'reading');
}

export async function finishPdfReview(result) {
  app.pdfReview = null;
  toast(`Kitap yeniden oluşturuldu (${result.chapters.length} bölüm).`, 'ok');
  await openPdfResult(result);
}

// F248: Mevcut EPUB dosyasini duzenleme ekraninda acar (yol verilmezse dosya secim penceresi acilir).
export async function openEpubEditor(path = null, target = 'reading') {
  app.busy = path ? 'EPUB açılıyor…' : '';
  const summary = await act('epub_edit_open', path).finally(() => (app.busy = ''));
  if (!summary) return;
  app.pdfReview = null;
  app.epubEditor = { path: summary.path, target, summary };
  app.view = 'epubeditor';
}

export function closeEpubEditor() {
  const target = app.epubEditor?.target || 'reading';
  app.epubEditor = null;
  go(target === 'books' ? 'books' : 'reading');
}

export async function finishEpubEditor(result) {
  const target = app.epubEditor?.target || 'reading';
  const savedPath = result?.summary?.path || app.epubEditor?.path;
  app.epubEditor = null;
  toast(`EPUB kaydedildi (${result?.summary?.chapters?.length ?? 0} bölüm).`, 'ok');
  if (target === 'books') {
    if (savedPath && app.books.book.epub === savedPath) {
      const snapshot = await act('book_choose_epub', savedPath);
      if (snapshot) applyBookSnapshot(snapshot);
    }
    go('books');
    return;
  }
  let bookId = result?.book_id;
  if (!bookId && savedPath) {
    const added = await act('shelf_add', [savedPath]);
    if (added?.added?.length) bookId = added.added[0];
    if (added?.books) app.shelf = added.books;
  } else {
    const books = await call('shelf_list');
    if (Array.isArray(books)) app.shelf = books;
  }
  if (bookId) {
    const data = await act('reader_open', bookId);
    if (data) app.reading = { book: data, section: data.position.section, offset: data.position.offset, percent: data.percent };
  }
  go('reading');
}

async function openPdfResult(result) {
  if (!result || result.error) return;
  if (result.target === 'books') {
    const snapshot = await act('book_choose_epub', result.epub);
    if (snapshot) { applyBookSnapshot(snapshot); go('books'); }
    return;
  }
  const books = await call('shelf_list');
  if (Array.isArray(books)) app.shelf = books;
  const data = result.book_id ? await act('reader_open', result.book_id) : null;
  if (data) app.reading = { book: data, section: data.position.section, offset: data.position.offset, percent: data.percent };
  go('reading');
}

// Ayarlar'i belirli bir kategoride acar (orn. sesli okumada motor yoksa 'voice').
export function openSettings(tab) {
  app.settingsTab = tab;
  go('settings');
}

export function go(view) {
  app.view = view;
  if (VIEWS.includes(view)) call('save_ui_prefs', { view });
}

export function toggleSidebar() {
  app.sideCollapsed = !app.sideCollapsed;
  call('save_ui_prefs', { sidebar_collapsed: app.sideCollapsed });
}

// --- genel sohbet ---
export async function refreshConversations() {
  const result = await call('assistant_list');
  if (result?.items) app.conversations = result.items;
}

export async function loadAssistant() {
  app.assistant = await call('assistant_state');
  refreshConversations();
}

// --- dosya incele ---
export async function refreshFiles() {
  const result = await call('files_recent');
  if (result?.items) app.files = result.items;
}

// Dosyayi listeye ekler ve acar (video: oynatici, belge: goruntuleyici; ikisi de soru sor).
export async function inspectFile(path, at = null) {
  const result = await act('files_touch', path);
  if (!result) return;
  app.files = result.items;
  await openFile({ path }, at, 'files');
}
