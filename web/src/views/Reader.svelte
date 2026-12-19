<script>
  // Okuma ekrani ve sesli okuma (Cevirgec Reader): bolum cizimi, icindekiler, yer imleri, cumle cumle okuma.
  import { tick, untrack } from 'svelte';
  import Icon from '../lib/Icon.svelte';
  import { app, act, toast, saveReaderPrefs, saveTtsPrefs, READER_DEFAULTS, openEpubEditor } from '../lib/state.svelte.js';
  import { call } from '../lib/api.js';
  import { confirm, choose } from '../lib/confirm.svelte.js';
  import { segment, QUOTE_DEFAULTS } from '../lib/sentences.js';
  import { player, play, pause, resume, stop, step, setSpeed, setSentences, setHooks, setPauses, replay } from '../lib/player.svelte.js';
  import { openMenu } from '../lib/menu.svelte.js';
  import { resolvePauses, pauseAfter } from '../lib/pauses.js';
  import VoicePicker from '../components/VoicePicker.svelte';
  import BookChat from '../components/BookChat.svelte';
  import FocusReader from '../components/FocusReader.svelte';
  import AudiobookModal from '../components/AudiobookModal.svelte';
  import { findRanges, highlight as markMatches, clearHighlight } from '../lib/booksearch.js';

  let { onclose } = $props();

  const book = $derived(app.reading.book);
  let html = $state('');
  let loading = $state(false);
  let panel = $state('toc');          // 'toc' | 'bookmarks' | 'search' | null
  let showAa = $state(false);
  let chatOpen = $state(false);       // F146: Kitaba sor paneli
  // F147: kitap ici arama (Ctrl+F): {query, results, total, more} ve secili sonuc
  let searchQuery = $state('');
  let search = $state(null);
  let searchAt = $state(-1);
  let searching = $state(false);
  let searchInput = $state();
  let pageWrap = $state();
  let article = $state();
  let saveTimer = null;
  let sentences = $state.raw([]);
  let breaks = new Set();   // sentences that end a paragraph
  const SPEEDS = [0.8, 1, 1.25, 1.5, 1.75, 2];

  const PAPERS = {
    theme: null,
    dark: { bg: '#111114', ink: '#dcdce0' },
    sepia: { bg: '#f4ecd8', ink: '#3b2f1e' },
    light: { bg: '#fbfaf7', ink: '#26241f' },
  };
  const paper = $derived(PAPERS[app.reader.paper] ?? null);
  const section = $derived(app.reading.section);
  const sectionCount = $derived(book?.sections.length ?? 0);
  const sectionTitle = $derived(book?.sections[section]?.title || `Bölüm ${section + 1}`);
  const currentToc = $derived(book ? book.toc.reduce((found, entry, i) => (entry.section <= section ? i : found), -1) : -1);
  const bookmarkHere = $derived(book?.bookmarks.find((b) => b.section === section && Math.abs(b.offset - app.reading.offset) < 0.015) ?? null);

  async function load(number, { offset = 0, anchor = '', continueReading = false } = {}) {
    if (!book || number < 0 || number >= sectionCount) return;
    if (player.active && !continueReading) stop();
    resetPull();
    savePosition(true);
    loading = true;
    const result = await act('reader_section', book.id, number);
    loading = false;
    if (!result) return;
    html = result.html;
    app.reading.section = number;
    app.reading.offset = offset;
    await tick();
    const images = [...pageWrap.querySelectorAll('img')];
    await Promise.all(images.map((img) => img.decode?.().catch(() => {})));
    const target = anchor ? pageWrap.querySelector(`[id="${CSS.escape(anchor)}"]`) : null;
    if (target) target.scrollIntoView({ block: 'start' });
    else pageWrap.scrollTop = offset * Math.max(0, pageWrap.scrollHeight - pageWrap.clientHeight);
    ({ sentences, breaks } = segment(article, splitOptions()));
    focusStart = 0;
    showMatches();
    setSentences(sentences, { book: book.id, language: book.language || 'tr', breaks });
    savePosition(true);
  }

  // ---- read aloud

  const splitOptions = () => ({ ...QUOTE_DEFAULTS, ...(app.ttsPrefs.split ?? {}) });

  // F170: Drama 3 duygu etiketleri okurken cikarilmaz; kitapliktan olusturulan etiketli surum varsa ve kitabin motoru
  // etiket destekliyorsa (Drama 3) okuyucuda acilip kapatilabilir. Etiket yalnizca sunucuya giden metne eklenir
  // (tts_say arka ucta bulur), okuyucudaki metin degismez.
  let emotions = $state(null);   // {info, engine, enabled}
  async function refreshEmotions() {
    const result = book ? await call('tts_emotions_info', book.id, book.language || 'tr').catch(() => null) : null;
    emotions = result && !result.error ? result : null;
  }
  $effect(() => {
    book?.id; app.emotionBooks; app.ttsPrefs.voices; app.ttsPrefs.emotion_tags;
    untrack(refreshEmotions);
  });
  async function toggleEmotions() {
    app.ttsPrefs.emotion_tags = emotions?.enabled ? 'off' : 'on';
    await saveTtsPrefs();
    await voiceChanged();   // hazir cumle sayisi etikete gore degisir; okuyorsa kaldigi cumleden surer
  }

  // F239 (deneysel): cok sesli okuma. Karakter atamasi olan kitapta 'Cok sesli' cipi Karakter sesleri penceresini acar;
  // sesler arka ucta secilir (tts_say/tts_plan/tts_prepare ayni yoldan), pencere kapaninca hazir sayisi yenilenir.
  let castInfo = $state(null);   // {info: {enabled, voices, characters ...}}
  async function refreshCast() {
    const result = book && app.castBooks.includes(book.id) ? await call('tts_cast_info', book.id, book.language || 'tr').catch(() => null) : null;
    castInfo = result && !result.error && result.info ? result : null;
  }
  $effect(() => {
    book?.id; app.castBooks; app.ttsPrefs.voices;
    untrack(refreshCast);
  });
  const multiVoice = $derived(Boolean(castInfo?.info?.enabled && Object.keys(castInfo.info.voices ?? {}).length));
  let castOpen = false;
  $effect(() => {
    const open = app.castModal?.book === book?.id;
    if (castOpen && !open) untrack(async () => { await refreshCast(); await voiceChanged(); });
    castOpen = open;
  });

  $effect(() => setPauses(resolvePauses(app.ttsPrefs.pauses)));
  function highlight(index) {
    for (const el of article?.querySelectorAll('.s.now') ?? []) el.classList.remove('now');
    const spans = article?.querySelectorAll(`.s[data-i="${index}"]`) ?? [];
    for (const el of spans) el.classList.add('now');
    const first = spans[0];
    if (first) {
      const box = first.getBoundingClientRect(), view = pageWrap.getBoundingClientRect();
      if (box.top < view.top + 40 || box.bottom > view.bottom - 60) first.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  }

  setHooks({
    onsentence: highlight,
    onerror: (message) => toast(message, 'error'),
    groups: () => chapterAudio.groups,
    loadEngine: ensureEngine,
    onrendered: () => { audioRevision++; },
    onend: async () => {
      if (section < sectionCount - 1) {
        await load(section + 1, { continueReading: true });
        if (player.active) play(0);
      } else {
        stop();
        highlight(-1);
        toast('Kitabın sonuna gelindi.');
      }
    },
  });

  let closed = false;
  $effect(() => () => { closed = true; stop(); });   // leaving the reader ends the reading session

  function firstVisibleSentence() {
    const top = pageWrap.getBoundingClientRect().top;
    const span = [...article.querySelectorAll('.s')].find((el) => el.getBoundingClientRect().bottom > top + 8);
    return span ? Number(span.dataset.i) : 0;
  }

  const LANGUAGE_NAMES = { tr: 'Türkçe', en: 'İngilizce', de: 'Almanca', fr: 'Fransızca', es: 'İspanyolca', it: 'İtalyanca' };

  // ---- prepared (cached) audio
  let cachedCount = $state(0);
  let audioRevision = $state(0);
  const preparing = $derived(Boolean(book && app.ttsPrepare?.book === book.id));
  const chapterAudio = $derived.by(() => {
    audioRevision; preparing; app.emotionBooks; app.ttsPrefs;
    const args = [book?.id, sentences, app.ttsPrefs.speed, book?.language || 'tr', [...breaks]];
    const groups = book && sentences.length ? call('tts_plan', ...args).then((result) => {
      if (!Array.isArray(result?.groups)) throw new Error(result?.error || 'Hazır sesler okunamadı.');
      return result.groups;
    }) : Promise.resolve([]);
    return { args, groups, voices: null };
  });

  function readyCount(groups) {
    return groups.reduce((sum, [start, end, ready]) => sum + (ready ? end - start + 1 : 0), 0);
  }

  // F190: bu bolumun baska bir sesle (kayitli ses, motor, yerel/bulut) hazirlanmis sesi; Hazirla menusunde
  // listelenir, tiklayinca o sese gecilir (yeniden hazirlamaya gerek kalmaz).
  let otherVoices = $state([]);
  let otherSearching = $state(false);
  function refreshOtherVoices(request, report = false) {
    if (request.voices && !report) return request.voices;
    otherSearching = true;
    const search = call('tts_cached_voices', ...request.args, report).catch(() => []).then((result) => {
      const voices = Array.isArray(result) ? result : [];
      if (request === chapterAudio && search === request.voices) {
        otherVoices = voices;
        otherSearching = false;
      }
      return voices;
    });
    request.voices = search;
    return search;
  }
  $effect(() => {
    const request = chapterAudio;
    cachedCount = 0;
    otherVoices = [];
    otherSearching = false;
    request.groups.then((groups) => {
      if (request !== chapterAudio) return;
      cachedCount = readyCount(groups);
      if (cachedCount < sentences.length && !preparing) refreshOtherVoices(request);
    }).catch(() => {});
  });

  async function useVoice(item) {
    showPrepare = false;
    const result = await act('tts_use_voice', item.key, book.language || 'tr');
    if (!result) return false;
    app.ttsPrefs = { ...app.ttsPrefs, ...result.tts };
    toast(`Ses değişti: ${item.label}`);
    await voiceChanged();
    return true;
  }

  async function ensureEngine() {
    app.tts = await call('tts_load', book.language || 'tr');
    while (app.tts.state === 'loading') await new Promise((r) => setTimeout(r, 200));
    if (app.tts.state === 'missing') {
      const key = (book.language || 'tr').split(/[-_]/)[0].toLowerCase();
      const go = await confirm({
        title: 'Ses motoru yok',
        message: `Bu kitabın dili ${LANGUAGE_NAMES[key] ?? `"${key}"`}; kurulu ses motorlarında bu dil için ses yok. ` +
          'Ayarlar → Sesli okuma bölümünden bu dili destekleyen bir motor kurabilirsiniz.',
        ok: 'Ayarlara git', cancel: 'Kapat',
      });
      if (go) { app.settingsTab = 'voice'; app.view = 'settings'; }
      return false;
    }
    if (app.tts.state !== 'ready') { toast(app.tts.message || 'Ses motoru yüklenemedi.', 'error'); return false; }
    return true;
  }

  async function togglePlay() {
    if (player.playing) { pause(); return; }
    if (player.active) { resume(); return; }
    if (!sentences.length) { toast('Bu bölümde okunacak metin yok.'); return; }
    if (!(await offerPreparedVoice()) || closed) return;
    setSpeed(app.ttsPrefs.speed);
    play(focus ? focusStart : firstVisibleSentence());
  }

  // F203: bolum baska bir sesle (kayitli ses, motor, yerel/bulut) secili sesten daha cok hazirlanmissa oynatmadan once
  // o ses onerilir; secili ses zaten en cok hazirlanan ise sorulmaz. false: vazgecildi.
  async function offerPreparedVoice() {
    const request = chapterAudio;
    let count;
    try { count = readyCount(await request.groups); }
    catch (error) { toast(error.message, 'error'); return false; }
    if (closed || request !== chapterAudio) return false;
    if (count === sentences.length) return true;
    const [best] = await refreshOtherVoices(request);
    if (closed || request !== chapterAudio) return false;
    if (!best || best.count <= count) return true;
    const choice = await choose({
      title: 'Hazırlanmış ses var',
      message: 'Bu bölümün sesi başka bir sesle daha çok hazırlanmış; o sesle hazır cümleler motor yüklenmeden okunur.',
      options: [
        { value: best.key, label: best.label, hint: `${best.count}/${best.total} cümle hazır` },
        { value: '', label: 'Seçili sesle devam et', hint: `${count}/${sentences.length} cümle hazır` },
      ],
      ok: 'Oku',
    });
    if (choice === null || closed || request !== chapterAudio) return false;
    if (choice) return useVoice(best);
    return true;
  }

  // F189: tam ekran okuma; okuma yokken ekranin ustundeki cumleden baslar.
  let focus = $state(false);
  let focusStart = $state(0);
  function openFocus() {
    showAa = false;
    focusStart = player.active ? Math.max(0, player.index) : html ? firstVisibleSentence() : 0;
    focus = true;
  }
  function closeFocus() {
    focus = false;
    if (player.index >= 0) tick().then(() => highlight(player.index));   // sayfa okunan yere kaysin
  }

  // F137: okuyan ses degisti. Okuyorsa motor yeni sesle hazirlanir ve ayni cumleden surer.
  async function voiceChanged() {
    const index = player.active ? player.index : null;
    if (player.active) stop();
    refreshEmotions();
    audioRevision++;
    if (index === null) return;
    setSpeed(app.ttsPrefs.speed);
    play(index);
  }

  function cycleSpeed() {
    const next = SPEEDS[(SPEEDS.indexOf(app.ttsPrefs.speed) + 1) % SPEEDS.length] ?? 1;
    app.ttsPrefs.speed = next;
    setSpeed(next);
    saveTtsPrefs();
  }

  let showPrepare = $state(false);

  // Renders this chapter, or every chapter from here to the end, into the cache in the background.
  async function prepare(toEnd) {
    showPrepare = false;
    if (app.ttsPrepare) return;
    // F186: paragraph ends (and chapter ends) go along so the sentences are grouped as the reader will ask for them.
    let list = sentences;
    const ends = [...breaks];
    if (toEnd) {
      list = [...sentences];
      for (let number = section + 1; number < sectionCount; number++) {
        const result = await call('reader_section', book.id, number);
        if (!result || result.error) continue;
        const holder = document.createElement('div');
        holder.innerHTML = result.html;
        const cut = segment(holder, splitOptions());
        if (list.length) ends.push(list.length - 1);
        ends.push(...[...cut.breaks].map((i) => i + list.length));
        list.push(...cut.sentences);
      }
    }
    if (!list.length) { toast('Hazırlanacak metin yok.'); return; }
    if (!(await ensureEngine())) return;
    const result = await act('tts_prepare', book.id, list, app.ttsPrefs.speed, book.language || 'tr', ends);
    if (result?.started) app.ttsPrepare = { book: book.id, done: 0, total: result.total };
  }

  function cancelPrepare() {
    call('tts_prepare_cancel');
  }

  // F205: yanlis okunan bir cumle obegini (okuyucunun birlikte istedigi cumleler) kitabin geri kalanina dokunmadan
  // yeniden seslendirir; onceki ses saklanir, menuden geri donulebilir.
  let redoing = $state(-1);

  function markGroup(start, end, on) {
    for (let i = start; i <= end; i++) for (const el of article?.querySelectorAll(`.s[data-i="${i}"]`) ?? []) el.classList.toggle('redo', on);
  }

  async function onPageMenu(event) {
    const sentence = event.target.closest('.s');
    if (!sentence || !book || window.getSelection()?.toString()) return;   // secili metinde normal menu (kopyala)
    event.preventDefault();
    const index = Number(sentence.dataset.i);
    const args = [book.id, sentences, index, app.ttsPrefs.speed, book.language || 'tr', [...breaks]];
    const info = await call('tts_redo_info', ...args).catch(() => null);
    const busy = redoing >= 0 || Boolean(app.ttsAudiobook);
    openMenu(event, [
      { label: 'Bu cümle öbeğini yeniden seslendir', icon: 'refresh', disabled: busy, action: () => redo(index) },
      { label: 'Önceki sesine dön', icon: 'history', disabled: busy || !info?.previous, action: () => redoUndo(index) },
      'sep',
      { label: 'Buradan oku', icon: 'play', action: () => readFrom(index) },
    ]);
  }

  async function readFrom(index) {
    setSpeed(app.ttsPrefs.speed);
    replay(index);
  }

  async function redo(index) {
    if (player.active) pause();
    if (!(await ensureEngine())) return;
    redoing = index;
    markGroup(index, index, true);
    const list = sentences;
    const result = await act('tts_redo', book.id, list, index, app.ttsPrefs.speed, book.language || 'tr', [...breaks]);
    markGroup(index, index, false);
    redoing = -1;
    if (!result || list !== sentences) return;
    toast(result.start === result.end ? `Cümle ${result.start + 1} yeniden seslendirildi.`
      : `Cümle ${result.start + 1}–${result.end + 1} yeniden seslendirildi.`, 'ok');
    audioRevision++;
    setSpeed(app.ttsPrefs.speed);
    replay(result.start);
  }

  async function redoUndo(index) {
    if (player.active) pause();
    const list = sentences;
    const result = await act('tts_redo_undo', book.id, list, index, app.ttsPrefs.speed, book.language || 'tr', [...breaks]);
    if (!result || list !== sentences) return;
    toast('Önceki ses geri getirildi (bir daha seçince yeni sese döner).', 'ok');
    audioRevision++;
    setSpeed(app.ttsPrefs.speed);
    replay(result.start);
  }

  let showExport = $state(false);

  // F141: kitabin bolumleri icindekilerin ust duzeyine gore; bir bolum birden cok EPUB kismindan olusabilir.
  function bookChapters() {
    const depth = Math.min(...book.toc.map((e) => e.depth ?? 0));
    const starts = [];
    for (const entry of book.toc) {
      if ((entry.depth ?? 0) !== depth || starts.some((s) => s.section === entry.section)) continue;
      starts.push({ section: entry.section, title: entry.title });
    }
    starts.sort((a, b) => a.section - b.section);
    if (!starts.length) return book.sections.map((s, i) => ({ from: i, to: i + 1, title: s.title || `Bölüm ${i + 1}` }));
    starts[0].section = 0;
    return starts.map((s, i) => ({ from: s.section, to: starts[i + 1]?.section ?? sectionCount, title: s.title }));
  }

  // F208: kitabin tamami penceresi (bicim, ses, video gorunumu); bolumleri pencere okur.
  let showAudiobook = $state(false);

  function openAudiobook() {
    showExport = false;
    if (!app.ttsAudiobook) showAudiobook = true;
  }

  async function readChapters() {
    const pauses = resolvePauses(app.ttsPrefs.pauses);
    const chapters = [];
    for (const part of bookChapters()) {
      // F186: breaks (paragraph and section ends) let the back end read the reader's groups, so prepared audio is used.
      // F207 sections: [okuyucu bolum no, ilk cumle] -- mp4'te kitap gorsellerinin sahneleri bununla bulunur.
      const chapter = { title: part.title, sentences: [], gaps: [], breaks: [], sections: [] };
      for (let number = part.from; number < part.to; number++) {
        const result = await call('reader_section', book.id, number);
        if (!result || result.error) continue;
        chapter.sections.push([number, chapter.sentences.length]);
        const holder = document.createElement('div');
        holder.innerHTML = result.html;
        const cut = segment(holder, splitOptions());
        if (chapter.sentences.length) chapter.breaks.push(chapter.sentences.length - 1);
        cut.sentences.forEach((text, i) => {
          if (cut.breaks.has(i)) chapter.breaks.push(chapter.sentences.length);
          chapter.sentences.push(text);
          chapter.gaps.push(pauseAfter(text, cut.breaks.has(i), pauses, app.ttsPrefs.speed));
        });
      }
      if (chapter.sentences.length) chapters.push(chapter);
    }
    return chapters;
  }

  // voice: tts_audiobook_voices satiri. Hazir olmayan ses kayit suresince okuyucunun sesi yapilir ve motor yuklenir
  // (eksik cumleler onunla uretilir), kayit bitince onceki ses geri doner; tamami hazirsa motor yuklenmeden yazilir.
  async function startAudiobook({ fmt, voice, video, chapters }) {
    let key = voice.current ? null : voice.key;
    let restore = null;
    const giveBack = async () => {
      if (!restore) return;
      app.ttsPrefs = restore;
      await saveTtsPrefs();
      await voiceChanged();
    };
    if (voice.count < voice.total) {
      if (key) {
        restore = $state.snapshot(app.ttsPrefs);
        const changed = await act('tts_use_voice', key, book.language || 'tr');
        if (!changed) return;
        app.ttsPrefs = { ...app.ttsPrefs, ...changed.tts };
        await voiceChanged();
        key = null;
      }
      if (!(await ensureEngine())) { await giveBack(); return; }
    }
    const result = await act('tts_audiobook', book.title, book.author ?? '', chapters, app.ttsPrefs.speed, book.id,
      book.language || 'tr', fmt, true, key, video, restore);
    if (!result?.started) { await giveBack(); return; }
    showAudiobook = false;
    const total = chapters.reduce((n, c) => n + c.sentences.length, 0);
    app.ttsAudiobook = { book: book.id, title: book.title, done: 0, total, chapter: 1, chapters: chapters.length,
      format: fmt };
  }

  async function exportSection() {
    showExport = false;
    if (app.ttsExport) return;
    if (!sentences.length) { toast('Bu bölümde kaydedilecek metin yok.'); return; }
    let groups;
    try { groups = await chapterAudio.groups; }
    catch (error) { toast(error.message, 'error'); return; }
    if (readyCount(groups) < sentences.length && !(await ensureEngine())) return;
    const pauses = resolvePauses(app.ttsPrefs.pauses);
    const gaps = sentences.map((text, i) => pauseAfter(text, breaks.has(i), pauses, app.ttsPrefs.speed));
    const result = await act('tts_export', `${book.title} - ${sectionTitle}`, sentences, app.ttsPrefs.speed, book.id,
      book.language || 'tr', gaps, [...breaks]);
    if (result?.started) app.ttsExport = { done: 0, total: sentences.length };
  }

  // F147: bolumun okunan orani (ekranin alt kenarina kadar) -- kitap sohbetinin "okudugum yere kadar" siniri
  let readFraction = $state(0);
  function bottomFraction() {
    if (!pageWrap || !pageWrap.scrollHeight) return 0;
    return Math.min(1, (pageWrap.scrollTop + pageWrap.clientHeight) / pageWrap.scrollHeight);
  }

  function currentOffset() {
    const max = pageWrap ? pageWrap.scrollHeight - pageWrap.clientHeight : 0;
    return max > 0 ? Math.min(1, pageWrap.scrollTop / max) : 0;
  }

  function savePosition(now = false) {
    if (!book || !pageWrap || !html) return;
    clearTimeout(saveTimer);
    app.reading.offset = currentOffset();
    readFraction = bottomFraction();
    const run = async () => {
      const percent = await call('reader_save_position', book.id, app.reading.section, app.reading.offset);
      if (typeof percent === 'number') {
        app.reading.percent = percent;
        const entry = app.shelf.find((b) => b.id === book.id);
        if (entry) { entry.percent = percent; entry.position = { section: app.reading.section, offset: app.reading.offset }; }
      }
    };
    if (now) run(); else saveTimer = setTimeout(run, 500);
  }

  // Show the book where it was left (also when coming back from another tab).
  let openedId = null;
  $effect(() => {
    if (book && book.id !== openedId) {
      openedId = book.id;
      untrack(() => load(app.reading.section, { offset: app.reading.offset }));
    }
  });

  function onPageClick(event) {
    const link = event.target.closest('a');
    const sentence = event.target.closest('.s');
    if (!link && sentence && player.active) { play(Number(sentence.dataset.i)); return; }
    if (!link) return;
    event.preventDefault();
    if (link.dataset.ext) act('reader_open_link', link.dataset.ext);
    else if (link.dataset.section !== undefined) {
      const number = Number(link.dataset.section);
      const anchor = link.dataset.anchor || '';
      if (number === section && anchor) pageWrap.querySelector(`[id="${CSS.escape(anchor)}"]`)?.scrollIntoView({ block: 'start', behavior: 'smooth' });
      else load(number, { anchor });
    }
  }

  // ---- scrolling on past either end of a chapter opens the next (or previous) one
  const PULL = 400;                   // extra wheel travel (px) needed at the edge
  let pull = $state({ dir: 0, amount: 0 });
  let pullTimer = null;
  let pullBlockedUntil = 0;

  function resetPull() {
    clearTimeout(pullTimer);
    if (pull.dir) pull = { dir: 0, amount: 0 };
  }

  function onWheel(event) {
    if (loading || event.ctrlKey || performance.now() < pullBlockedUntil) return;
    const dy = event.deltaY * (event.deltaMode === 1 ? 33 : event.deltaMode === 2 ? pageWrap.clientHeight : 1);
    const dir = Math.sign(dy);
    const atEdge = dir > 0 ? pageWrap.scrollTop + pageWrap.clientHeight >= pageWrap.scrollHeight - 2 : pageWrap.scrollTop <= 0;
    const target = section + dir;
    if (!dir || !atEdge || target < 0 || target >= sectionCount) { resetPull(); return; }
    const amount = Math.min(1, (pull.dir === dir ? pull.amount : 0) + Math.abs(dy) / PULL);
    pull = { dir, amount };
    clearTimeout(pullTimer);
    if (amount < 1) { pullTimer = setTimeout(resetPull, 700); return; }
    // Backwards lands at the end of the previous chapter so the text reads on continuously.
    pullBlockedUntil = Infinity;
    load(target, { offset: dir > 0 ? 0 : 1 }).finally(() => { pullBlockedUntil = performance.now() + 600; });
  }

  function visibleSnippet() {
    const top = pageWrap.getBoundingClientRect().top;
    const block = [...pageWrap.querySelectorAll('article p, article h1, article h2, article h3, article li')]
      .find((el) => el.getBoundingClientRect().bottom > top + 40 && el.textContent.trim());
    const text = (block?.textContent ?? '').replace(/\s+/g, ' ').trim();
    return text.length > 90 ? text.slice(0, 90) + '…' : text;
  }

  async function toggleBookmark() {
    if (!book) return;
    app.reading.offset = currentOffset();
    const result = bookmarkHere
      ? await act('reader_remove_bookmark', book.id, bookmarkHere.id)
      : await act('reader_add_bookmark', book.id, section, app.reading.offset, visibleSnippet() || sectionTitle);
    if (result) book.bookmarks = result;
  }

  async function removeBookmark(id) {
    const result = await act('reader_remove_bookmark', book.id, id);
    if (result) book.bookmarks = result;
  }

  function setPref(key, value) {
    app.reader[key] = value;
    saveReaderPrefs();
  }

  // ---- kitap ici arama (F147)
  async function openSearch() {
    panel = 'search';
    await tick();
    searchInput?.focus();
    searchInput?.select();
  }

  async function runSearch() {
    const query = searchQuery.trim();
    if (!query) return;
    if (search?.query === query && search.results.length) return go(searchAt + 1 < search.results.length ? searchAt + 1 : 0);
    searching = true;
    const result = await act('reader_search', book.id, query);
    searching = false;
    if (!result) return;
    search = { ...result, query };
    searchAt = -1;
    if (search.results.length) go(0);
    else clearHighlight();
  }

  function showMatches(current = -1) {
    if (!search?.query || panel !== 'search') return clearHighlight();
    markMatches(findRanges(article, search.query), current);
  }

  async function go(index) {
    const item = search?.results[index];
    if (!item) return;
    searchAt = index;
    if (item.section !== section) await load(item.section);
    const ranges = findRanges(article, search.query);
    markMatches(ranges, Math.min(item.index, ranges.length - 1));
  }

  function searchKey(event) {
    if (event.key === 'Enter' && event.shiftKey && search?.results.length) {
      event.preventDefault();
      go(searchAt > 0 ? searchAt - 1 : search.results.length - 1);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      runSearch();
    } else if (event.key === 'Escape') {
      panel = 'toc';
      clearHighlight();
    }
  }

  $effect(() => { if (panel !== 'search') untrack(() => clearHighlight()); });
  $effect(() => () => clearHighlight());

  function keydown(event) {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'f') { event.preventDefault(); openSearch(); return; }
    if (event.target.closest('input, textarea, select')) return;
    if (event.key === 'Escape') { showAa = false; if (focus) closeFocus(); }
    if (event.code === 'Space' && (player.active || focus) && (focus || !event.target.closest('button'))) { event.preventDefault(); togglePlay(); }
    if (event.altKey && event.key === 'ArrowRight') load(section + 1);
    if (event.altKey && event.key === 'ArrowLeft') load(section - 1);
  }

  function close() {
    savePosition(true);
    onclose();
  }

  const fonts = { serif: 'var(--serif)', sans: 'var(--sans)' };
</script>

<svelte:window onkeydown={keydown} onclick={(e) => { if (!e.target.closest('.aa, .aa-btn')) showAa = false; }} />

{#if book}
  <section class="reader">
    <div class="bar-top">
      <button class="icon-btn" title="Kitaplık" onclick={close}><Icon name="back" /></button>
      <button class="icon-btn" class:on={panel} title="İçindekiler ve yer imleri" onclick={() => (panel = panel ? null : 'toc')}><Icon name="list" /></button>
      <div class="ttl"><b>{book.title}</b><small>{sectionTitle}</small></div>
      <button class="icon-btn" class:on={bookmarkHere} title={bookmarkHere ? 'Yer imini kaldır' : 'Yer imi ekle'} onclick={toggleBookmark}>
        <Icon name={bookmarkHere ? 'bookmarkOn' : 'bookmark'} /></button>
      {#if book.path}
        <button class="icon-btn" title="EPUB'ı düzenle" aria-label="EPUB'ı düzenle" onclick={() => { savePosition(true); openEpubEditor(book.path, 'reading'); }}>
          <Icon name="pencil" /></button>
      {/if}
      <button class="icon-btn" title="Tam ekran okuma: yalnızca okunan parça" disabled={!sentences.length} onclick={openFocus}><Icon name="expand" /></button>
      <button class="icon-btn aa-btn" class:on={showAa} title="Görünüm" onclick={() => (showAa = !showAa)}><Icon name="type" /></button>
      <button class="icon-btn" class:on={chatOpen} title="Kitaba sor" onclick={() => (chatOpen = !chatOpen)}><Icon name="message" /></button>
    </div>

    {#if showAa}
      <div class="aa">
        <div class="r">Yazı boyutu
          <div class="seg">
            <button onclick={() => setPref('size', Math.max(14, app.reader.size - 1))}><Icon name="minus" size={14} /></button>
            <span class="val">{app.reader.size}</span>
            <button onclick={() => setPref('size', Math.min(32, app.reader.size + 1))}><Icon name="plus" size={14} /></button>
          </div>
        </div>
        <div class="r">Yazı tipi
          <div class="seg">
            <button class:on={app.reader.font === 'serif'} onclick={() => setPref('font', 'serif')}>Serif</button>
            <button class:on={app.reader.font === 'sans'} onclick={() => setPref('font', 'sans')}>Sans</button>
          </div>
        </div>
        <div class="r">Satır aralığı
          <div class="seg">
            {#each [[1.5, 'Sık'], [1.75, 'Normal'], [2.05, 'Geniş']] as [value, label]}
              <button class:on={app.reader.leading === value} onclick={() => setPref('leading', value)}>{label}</button>
            {/each}
          </div>
        </div>
        <div class="r">Sütun genişliği
          <div class="seg">
            {#each [[600, 'Dar'], [680, 'Orta'], [820, 'Geniş']] as [value, label]}
              <button class:on={app.reader.width === value} onclick={() => setPref('width', value)}>{label}</button>
            {/each}
          </div>
        </div>
        <div class="r">Sayfa
          <div class="papers">
            {#each Object.entries(PAPERS) as [key, value]}
              <button class="paper" class:on={app.reader.paper === key} title={{ theme: 'Tema', dark: 'Koyu', sepia: 'Sepya', light: 'Açık' }[key]}
                style:background={value ? value.bg : 'var(--panel)'} style:color={value ? value.ink : 'var(--text)'}
                onclick={() => setPref('paper', key)}>A</button>
            {/each}
          </div>
        </div>
        <button class="btn sm reset" onclick={() => { app.reader = { ...READER_DEFAULTS }; saveReaderPrefs(); }}>Varsayılana dön</button>
      </div>
    {/if}

    <div class="body">
      {#if panel}
        <nav class="side">
          <div class="tabs">
            <button class="tab" class:on={panel === 'toc'} onclick={() => (panel = 'toc')}>İçindekiler</button>
            <button class="tab" class:on={panel === 'bookmarks'} onclick={() => (panel = 'bookmarks')}>Yer imleri {book.bookmarks.length || ''}</button>
            <button class="tab" class:on={panel === 'search'} title="Kitapta ara (Ctrl+F)" onclick={openSearch}>Ara</button>
          </div>
          {#if panel === 'search'}
            <div class="search">
              <input class="field" bind:this={searchInput} bind:value={searchQuery} onkeydown={searchKey}
                placeholder="Kelime ya da cümle…" title="Enter: ara / sonraki · Shift+Enter: önceki · Esc: kapat" />
              <span class="dim count">
                {#if searching}Aranıyor…{:else if search && search.query === searchQuery.trim()}
                  {search.total ? `${searchAt + 1} / ${search.total} eşleşme${search.more ? ` (ilk ${search.results.length} listelendi)` : ''}` : 'Eşleşme yok'}
                {/if}
              </span>
            </div>
          {/if}
          <div class="list">
            {#if panel === 'toc'}
              {#each book.toc as entry, i}
                <button class="entry" class:on={i === currentToc} style:padding-left="{12 + entry.depth * 14}px"
                  onclick={() => load(entry.section, { anchor: entry.anchor })}>{entry.title}</button>
              {/each}
            {:else if panel === 'search'}
              {#each search?.results ?? [] as item, i}
                {#if i === 0 || search.results[i - 1].section !== item.section}
                  <div class="group">{item.title || `Bölüm ${item.section + 1}`}</div>
                {/if}
                <button class="entry hit" class:on={i === searchAt} onclick={() => go(i)}>
                  {item.before} <mark>{item.match}</mark> {item.after}</button>
              {/each}
            {:else}
              {#each book.bookmarks as mark (mark.id)}
                <div class="mark">
                  <button class="entry" onclick={() => load(mark.section, { offset: mark.offset })}>
                    <small>{book.sections[mark.section]?.title || `Bölüm ${mark.section + 1}`}</small>{mark.label}</button>
                  <button class="icon-btn del" title="Yer imini sil" onclick={() => removeBookmark(mark.id)}><Icon name="x" size={14} /></button>
                </div>
              {:else}
                <div class="empty">Henüz yer imi yok. Üstteki yer imi düğmesiyle bulunduğunuz yeri işaretleyin.</div>
              {/each}
            {/if}
          </div>
        </nav>
      {/if}

      <div class="page-wrap" bind:this={pageWrap} onscroll={() => savePosition()} onwheel={onWheel}
        style:--paper={paper ? paper.bg : 'var(--panel)'} style:--ink={paper ? paper.ink : 'var(--text)'}>
        {#if html && section > 0}
          <button class="chapter-nav prev" style:--pull={pull.dir < 0 ? pull.amount : 0} onclick={() => load(section - 1)}>
            <Icon name="back" size={16} /> Önceki bölüm</button>
        {/if}
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
        <article class="page selectable" class:faded={loading} class:listening={player.active} bind:this={article} onclick={onPageClick} oncontextmenu={onPageMenu}
          style:font-size="{app.reader.size}px" style:line-height={app.reader.leading}
          style:font-family={fonts[app.reader.font]} style:max-width="{app.reader.width}px">
          {@html html}
          {#if html && section < sectionCount - 1}
            <button class="chapter-nav next" style:--pull={pull.dir > 0 ? pull.amount : 0} onclick={() => load(section + 1)}>
              Sonraki bölüm <Icon name="forward" size={16} /></button>
            <div class="pull-hint no-tts">ya da kaydırmaya devam edin</div>
          {:else if html}
            <div class="the-end no-tts">Kitabın sonu</div>
          {/if}
        </article>
      </div>
      {#if chatOpen}<BookChat {book} {section} fraction={readFraction} ongo={(n) => load(n)} onclose={() => (chatOpen = false)} />{/if}
    </div>

    <div class="player">
      <div class="track book" title="Kitapta %{Math.round(app.reading.percent)}"><i style:width="{app.reading.percent}%"></i></div>
      <div class="left">
        <button class="icon-btn" title="Önceki bölüm (Alt+←)" disabled={section <= 0} onclick={() => load(section - 1)}><Icon name="back" /></button>
        <div class="where">
          <b>Bölüm {section + 1} / {sectionCount} · %{Math.round(app.reading.percent)}</b>
          <small>{#if app.tts.state === 'loading'}{app.tts.message || 'Ses modeli yükleniyor…'}{:else if player.active}Cümle {player.index + 1} / {player.total} · {app.engines.find((e) => e.id === app.tts.engine)?.name ?? ''}{#if player.waiting} · hazırlanıyor…{/if}{:else}{sectionTitle}{/if}</small>
        </div>
      </div>
      <div class="controls">
        <button class="icon-btn" title="Önceki cümle" disabled={!player.active} onclick={() => step(-1)}><Icon name="prev" /></button>
        <button class="play" title={player.playing ? 'Duraklat (Boşluk)' : 'Sesli oku'} onclick={togglePlay}>
          <Icon name={player.playing ? 'pause' : 'play'} size={20} /></button>
        <button class="icon-btn" title="Sonraki cümle" disabled={!player.active} onclick={() => step(1)}><Icon name="next" /></button>
        {#if player.active}<button class="icon-btn" title="Okumayı bitir" onclick={() => { stop(); highlight(-1); }}><Icon name="stop" /></button>{/if}
      </div>
      <div class="right">
        <VoicePicker onchange={voiceChanged} />
        {#if emotions?.info && emotions.engine}
          <button class="chip" class:acc={emotions.enabled} onclick={toggleEmotions}
            title={`Duygu etiketli okuma ${emotions.enabled ? 'açık' : 'kapalı'}: ${emotions.info.tagged} konuşma etiketli. Tıklayınca ${emotions.enabled ? 'kapanır' : 'açılır'}.`
              + (emotions.missing?.length ? ` Ayarlarda yeni seçilen ${emotions.missing.join(' ')} bu kitapta yok: kitaplıktan yeniden etiketleyin.` : '')}>
            <Icon name="sparkles" size={14} />Duygulu</button>
        {/if}
        {#if castInfo}
          <button class="chip" class:acc={multiVoice}
            onclick={() => (app.castModal = { book: book.id, title: book.title, language: book.language || 'tr' })}
            title={`Çok sesli okuma (deneysel) ${multiVoice ? 'açık' : 'kapalı'}: ${castInfo.info.characters?.length ?? 0} karakter, ` +
              `${Object.keys(castInfo.info.voices ?? {}).length} tanesine ses seçildi. Tıklayınca karakter sesleri açılır.`}>
            <Icon name="users" size={14} />Çok sesli</button>
        {/if}
        <button class="chip acc" title="Okuma hızı" onclick={cycleSpeed}>{app.ttsPrefs.speed.toLocaleString('tr-TR')}×</button>
        {#if app.ttsPrepare?.book === book.id}
          <button class="chip acc" title="Hazırlamayı durdur" onclick={cancelPrepare}>
            Hazırlanıyor {app.ttsPrepare.done}/{app.ttsPrepare.total} <Icon name="x" size={12} /></button>
        {:else}
          <div class="prep">
            <button class="chip" class:ready={sentences.length && cachedCount === sentences.length}
              title="Sesi önceden üretip saklar; hazır bölümler motor yüklenmeden anında okunur"
              disabled={Boolean(app.ttsPrepare)} onclick={() => { showPrepare = !showPrepare; if (showPrepare) refreshOtherVoices(chapterAudio, true); }}>
              <Icon name={sentences.length && cachedCount === sentences.length ? 'check' : 'headphones'} size={14} />
              {sentences.length && cachedCount === sentences.length ? 'Hazır' : cachedCount ? `Hazır ${cachedCount}/${sentences.length}` : 'Hazırla'}
              {#if otherVoices.length && cachedCount < sentences.length}<span class="badge" title="Bu bölüm başka seslerle de hazırlanmış">{otherVoices.length}</span>{/if}</button>
            {#if showPrepare}
              <div class="prep-menu">
                {#if otherVoices.length}
                  <div class="menu-head">Başka seslerle hazır · tıklayınca o sese geçer</div>
                  {#each otherVoices as item (item.key)}
                    <button class="voice" onclick={() => useVoice(item)}>
                      <Icon name={item.count === item.total ? 'check' : 'headphones'} size={14} />
                      <span class="vl">{item.label}</span><span class="vc" class:full={item.count === item.total}>{item.count}/{item.total} hazır</span></button>
                  {/each}
                {:else}
                  <div class="menu-head">{otherSearching ? 'Başka seslerle hazırlanan sesler aranıyor…' : 'Bu bölüm başka bir sesle hazırlanmamış'}</div>
                {/if}
                <div class="menu-sep"></div>
                {#if multiVoice}<div class="menu-head">Çok sesli: önce anlatıcının, sonra her karakterin cümleleri hazırlanır</div>{/if}
                <button onclick={() => prepare(false)}>Bu bölümü hazırla</button>
                <button onclick={() => prepare(true)}>Buradan kitabın sonuna kadar hazırla</button>
              </div>
            {/if}
          </div>
        {/if}
        {#if app.ttsAudiobook}
          <button class="chip acc" title={app.ttsAudiobook.reading ? 'Bölümler okunuyor…' : 'Sesli kitap kaydını durdur (biten bölümler saklanır, sonra kaldığı yerden sürer)'}
            disabled={app.ttsAudiobook.reading} onclick={() => call('tts_audiobook_cancel')}>
            <Icon name="headphones" size={14} />{app.ttsAudiobook.reading ? 'Sesli kitap hazırlanıyor…'
              : app.ttsAudiobook.video != null ? `Video yazılıyor · %${Math.floor(app.ttsAudiobook.video * 100)}`
              : `Sesli kitap ${app.ttsAudiobook.chapter}/${app.ttsAudiobook.chapters} · %${app.ttsAudiobook.total ? Math.floor((app.ttsAudiobook.done * 100) / app.ttsAudiobook.total) : 0}`}
            {#if !app.ttsAudiobook.reading}<Icon name="x" size={12} />{/if}</button>
        {/if}
        <div class="prep">
          <button class="chip" title="Sesi dosyaya kaydet: bu bölüm ya da kitabın tamamı (sesli kitap)" disabled={Boolean(app.ttsExport)}
            onclick={() => (showExport = !showExport)}>
            <Icon name="download" size={14} />{app.ttsExport ? `Kaydediliyor ${app.ttsExport.done}/${app.ttsExport.total}` : 'Kaydet'}</button>
          {#if showExport}
            <div class="prep-menu">
              {#if multiVoice}<div class="menu-head">Çok sesli: karakter sesleriyle kaydedilir (okuyucunun sesi seçiliyken)</div>{/if}
              <button onclick={exportSection}>Bu bölümü WAV olarak kaydet</button>
              <button disabled={Boolean(app.ttsAudiobook)} onclick={openAudiobook}
                title="Video (tam ekran okuyucu gibi), M4B ya da MP3; ses ve görünüm seçilir">Kitabın tamamı: sesli kitap ya da video…</button>
            </div>
          {/if}
        </div>
        <button class="icon-btn" title="Sonraki bölüm (Alt+→)" disabled={section >= sectionCount - 1} onclick={() => load(section + 1)}><Icon name="forward" /></button>
      </div>
    </div>
    {#if focus}
      <FocusReader {sentences} start={focusStart} title={book.title} subtitle={sectionTitle} {paper} font={fonts[app.reader.font]}
        book={book.id} {section}
        ontoggle={togglePlay} onclose={closeFocus} />
    {/if}
    {#if showAudiobook}
      <AudiobookModal {book} {paper} {section} sample={sentences.find((s) => s.length > 60) ?? sentences[0] ?? ''}
        collect={readChapters} onsave={startAudiobook} onclose={() => (showAudiobook = false)} />
    {/if}
  </section>
{/if}

<style>
  .reader { display: flex; flex-direction: column; height: 100%; min-height: 0; position: relative; }
  .bar-top { display: flex; align-items: center; gap: 6px; padding: 12px 20px; border-bottom: 1px solid var(--outline); }
  .ttl { flex: 1; min-width: 0; margin-left: 6px; }
  .ttl b, .ttl small { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .ttl small { color: var(--dim); }
  .icon-btn.on { color: var(--accent); }

  .aa { position: absolute; right: 20px; top: 62px; width: 300px; background: var(--overlay); border: 1px solid var(--outline); border-radius: 14px;
    padding: 10px 14px 14px; box-shadow: 0 8px 28px var(--shadow); z-index: 10; }
  .aa .r { display: flex; align-items: center; justify-content: space-between; padding: 7px 0; font-size: 13px; color: var(--secondary); gap: 10px; }
  .seg { display: flex; align-items: center; background: var(--surface); border-radius: 999px; padding: 3px; }
  .seg button { padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; color: var(--secondary); display: grid; place-items: center; }
  .seg button.on { background: var(--surface-active); color: var(--text); }
  .seg button:hover { color: var(--text); }
  .val { min-width: 26px; text-align: center; font-weight: 700; font-size: 12px; color: var(--text); }
  .papers { display: flex; gap: 8px; }
  .paper { width: 30px; height: 30px; border-radius: 50%; border: 2px solid var(--outline); font: 600 12px var(--serif); }
  .paper.on { border-color: var(--accent); }
  .reset { width: 100%; margin-top: 8px; }

  .body { flex: 1; display: flex; min-height: 0; }
  .side { width: 280px; flex: none; border-right: 1px solid var(--outline); background: var(--panel); display: flex; flex-direction: column; min-height: 0; }
  .tabs { display: flex; gap: 6px; padding: 12px 10px 8px; }
  .tab { padding: 5px 12px; border-radius: 999px; font-weight: 600; font-size: 12px; color: var(--secondary); }
  .tab.on { background: var(--text); color: var(--window); }
  .list { overflow: auto; padding: 0 8px 12px; }
  .entry { display: block; width: 100%; text-align: left; padding: 7px 12px; border-radius: 8px; color: var(--secondary); font-size: 13px; }
  .entry:hover { background: var(--surface-hover); color: var(--text); }
  .entry.on { color: var(--accent); background: var(--surface); font-weight: 600; }
  .entry small { display: block; color: var(--dim); font-size: 11px; }
  .search { display: flex; flex-direction: column; gap: 4px; padding: 0 10px 8px; }
  .search .count { font-size: 11.5px; min-height: 15px; }
  .group { font-size: 11px; font-weight: 600; color: var(--dim); padding: 10px 12px 2px; text-transform: uppercase; letter-spacing: .04em; }
  .hit { font-size: 12.5px; line-height: 1.45; }
  .hit mark { background: color-mix(in srgb, var(--accent) 35%, transparent); color: inherit; border-radius: 3px; padding: 0 1px; }
  :global(::highlight(book-search)) { background-color: color-mix(in srgb, var(--accent) 30%, transparent); }
  :global(::highlight(book-search-now)) { background-color: var(--accent); color: var(--on-accent); }
  .mark { display: flex; align-items: center; }
  .mark .entry { flex: 1; min-width: 0; }
  .del { width: 28px; height: 28px; opacity: 0; }
  .mark:hover .del { opacity: 1; }

  .page-wrap { flex: 1; overflow: auto; background: var(--paper); color: var(--ink); }
  .page { margin: 0 auto; padding: 48px 32px 80px; color: var(--ink); transition: opacity .15s; overflow-wrap: break-word; }
  .page.faded { opacity: .4; }
  .page :global(p) { margin: 0 0 .2em; text-indent: 1.5em; }
  .page :global(p:first-child), .page :global(h1 + p), .page :global(h2 + p), .page :global(h3 + p), .page :global(hr + p) { text-indent: 0; }
  .page :global(h1), .page :global(h2), .page :global(h3), .page :global(h4) { font-weight: 600; line-height: 1.3; margin: 1.4em 0 .8em; text-align: center; text-indent: 0; }
  .page :global(h1) { font-size: 1.5em; }
  .page :global(h2) { font-size: 1.3em; }
  .page :global(h3) { font-size: 1.1em; }
  .page :global(img) { max-width: 100%; height: auto; display: block; margin: 1em auto; border-radius: 4px; }
  .page :global(blockquote) { margin: 1em 0; padding-left: 1em; border-left: 3px solid color-mix(in srgb, var(--ink) 25%, transparent); font-style: italic; }
  .page :global(hr) { border: 0; text-align: center; margin: 1.5em 0; }
  .page :global(hr)::after { content: '* * *'; letter-spacing: .5em; color: color-mix(in srgb, var(--ink) 50%, transparent); }
  .page :global(a) { color: var(--accent); text-decoration: none; cursor: pointer; }
  .page :global(a:hover) { text-decoration: underline; }
  .page :global(ul), .page :global(ol) { padding-left: 1.5em; margin: .6em 0; }
  .page :global(table) { border-collapse: collapse; margin: 1em 0; font-size: .9em; }
  .page :global(td), .page :global(th) { border: 1px solid color-mix(in srgb, var(--ink) 25%, transparent); padding: .3em .6em; }
  .page :global(.align-center) { text-align: center; text-indent: 0; }
  .page :global(.align-right) { text-align: right; text-indent: 0; }
  .page :global(sup) { line-height: 0; }
  .page :global([data-note]) { font-size: .85em; opacity: .85; }
  /* --pull (0..1) fills the button while the reader scrolls on past the chapter's edge. */
  .chapter-nav { display: flex; align-items: center; gap: 6px; padding: 10px 18px; border-radius: 999px; color: var(--ink); font: 600 14px var(--sans);
    background: linear-gradient(90deg, color-mix(in srgb, var(--accent) 35%, transparent) calc(var(--pull, 0) * 100%), color-mix(in srgb, var(--ink) var(--tint, 10%), transparent) 0); }
  .chapter-nav:hover { --tint: 16%; }
  .chapter-nav.next { margin: 48px auto 0; }
  .chapter-nav.prev { margin: 24px auto -24px; padding: 7px 14px; font-size: 13px; opacity: .75; }
  .chapter-nav.prev:hover { opacity: 1; }
  .pull-hint { text-align: center; margin-top: 8px; font: 12px var(--sans); opacity: .45; }
  .the-end { text-align: center; margin-top: 48px; font: 600 13px var(--sans); letter-spacing: .12em; text-transform: uppercase; opacity: .5; }

  .page.listening :global(.s) { cursor: pointer; border-radius: 3px; }
  .page.listening :global(.s:hover) { background: color-mix(in srgb, var(--accent) 10%, transparent); }
  .page :global(.s.redo) { background: color-mix(in srgb, var(--warning) 22%, transparent); animation: redo-pulse 1.2s ease-in-out infinite; }
  @keyframes redo-pulse { 50% { opacity: .55; } }
  .page :global(.s.now) { background: color-mix(in srgb, var(--accent) 26%, transparent); box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 26%, transparent); }

  .player { position: relative; display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 16px; padding: 10px 16px; border-top: 1px solid var(--outline); background: var(--panel); }
  /* Dar pencerede sag taraftaki dugmeler (ses secici, hiz, Hazirla, Kaydet) ortadaki oynaticinin ustune binmesin. */
  @media (max-width: 1360px) {
    .player { grid-template-columns: minmax(0, 1fr) auto auto; }
  }
  .player .book { position: absolute; left: 0; right: 0; top: -1px; height: 2px; border-radius: 0; background: transparent; }
  .left, .right { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .right { justify-content: flex-end; }
  .where { min-width: 0; }
  .where b, .where small { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .where b { font-size: 13px; }
  .where small { color: var(--dim); font-size: 12px; }
  .controls { display: flex; align-items: center; gap: 6px; }
  .play { width: 44px; height: 44px; border-radius: 50%; background: var(--text); color: var(--window); display: grid; place-items: center; }
  .play:hover { transform: scale(1.05); }
  .chip { height: 30px; padding: 0 12px; border-radius: 999px; background: var(--surface); font-size: 12px; font-weight: 600; display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
  .chip:not(:disabled):hover { background: var(--surface-hover); }
  .chip.acc { color: var(--accent); min-width: 54px; justify-content: center; }
  .chip.ready { color: var(--ok); }
  .prep { position: relative; }
  .prep-menu { position: absolute; bottom: 38px; right: 0; background: var(--overlay); border: 1px solid var(--outline); border-radius: 10px;
    padding: 4px; box-shadow: 0 8px 28px var(--shadow); z-index: 20; white-space: nowrap; }
  .prep-menu button { display: block; width: 100%; text-align: left; padding: 8px 12px; border-radius: 7px; font-size: 13px; }
  .prep-menu button:hover { background: var(--surface-hover); }
  .prep-menu .voice { display: flex; align-items: center; gap: 8px; }
  .prep-menu .vl { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
  .prep-menu .vc { color: var(--dim); font-size: 12px; font-weight: 600; margin-left: 12px; }
  .prep-menu .vc.full { color: var(--ok); }
  .menu-head { font-size: 11px; font-weight: 700; color: var(--dim); padding: 6px 12px 4px; }
  .menu-sep { height: 1px; background: var(--outline); margin: 4px 6px; }
  .badge { min-width: 16px; height: 16px; padding: 0 4px; border-radius: 999px; background: var(--accent); color: var(--on-accent);
    font-size: 10px; display: grid; place-items: center; }
</style>
