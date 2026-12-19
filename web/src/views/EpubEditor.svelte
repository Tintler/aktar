<script>
  // Mevcut EPUB duzenleyici (F248): ustveri (kitap adi, yazar, dil), icindekiler tablosu ve bolum siralama
  // (yukari/asagi, kisim/alt bolum duzeyi, icindekiler gorunurlugu, birlestirme, bolme, silme) ve bolum metni.
  // Metni degistirilmemis bolumlerin orijinal XHTML, resim ve stilleri korunur.
  import Icon from '../lib/Icon.svelte';
  import { app, act, closeEpubEditor, finishEpubEditor, openPdfReview, toast } from '../lib/state.svelte.js';
  import { confirm, prompt } from '../lib/confirm.svelte.js';

  const session = $derived(app.epubEditor);
  let summary = $state(app.epubEditor.summary);
  let meta = $state({
    title: app.epubEditor.summary.title,
    author: app.epubEditor.summary.author,
    language: app.epubEditor.summary.language,
  });
  const initialChapters = makeChapters(app.epubEditor.summary.chapters);
  let chapters = $state(initialChapters);
  let languageChoices = $state([{ code: app.epubEditor.summary.language, label: app.epubEditor.summary.language }]);
  act('translation_languages').then((r) => { if (r) languageChoices = r.choices; });

  let selectedId = $state(initialChapters[0]?.id ?? null);
  let loadingSection = $state(false);
  let loadSeq = 0;
  let busy = $state(false);
  let nextSplitId = 1;
  let savedSig = $state('');
  let paraText = $state('');
  let paraTimer = null;

  function makeChapters(list) {
    return list.map((c) => ({
      id: c.id,
      sources: [...(c.sources ?? (c.source ? [c.source] : []))],
      title: c.title,
      level: c.level ? 1 : 0,
      in_toc: c.in_toc !== false,
      has_rich: Boolean(c.has_rich),
      preview: c.preview ?? '',
      edited: false,
      text: null,
      origText: null,
    }));
  }

  function signature() {
    return JSON.stringify({
      meta,
      chapters: chapters.map(({ title, level, in_toc, sources, edited }) => ({
        title, level, in_toc, sources, edited,
      })),
    });
  }
  savedSig = signature();

  const dirty = $derived(signature() !== savedSig);
  const selectedIndex = $derived(chapters.findIndex((c) => c.id === selectedId));
  const selected = $derived(selectedIndex >= 0 ? chapters[selectedIndex] : null);

  function splitParagraphs(raw) {
    return String(raw ?? '')
      .replace(/\r\n?/g, '\n')
      .split(/\n\s*\n/)
      .map((b) => b.replace(/\s+/g, ' ').trim())
      .filter(Boolean);
  }

  const currentText = $derived(selected ? (selected.text ?? '') : '');
  const currentParagraphs = $derived(paraText ? splitParagraphs(paraText) : []);

  function syncParaText(value, immediate = false) {
    if (paraTimer) { clearTimeout(paraTimer); paraTimer = null; }
    if (immediate) { paraText = value ?? ''; return; }
    paraTimer = setTimeout(() => { paraText = value ?? ''; paraTimer = null; }, 180);
  }

  async function selectChapter(chapter) {
    if (!chapter) return;
    selectedId = chapter.id;
    if (chapter.text !== null) { syncParaText(chapter.text, true); return; }
    syncParaText('', true);
    if (!chapter.sources.length) { chapter.text = ''; return; }
    const seq = ++loadSeq;
    loadingSection = true;
    const res = await act('epub_edit_section', session.path, chapter.sources);
    if (seq !== loadSeq) return;
    loadingSection = false;
    if (!res) return;
    chapter.has_rich = Boolean(res.has_rich);
    chapter.origText = res.text;
    chapter.text = res.text;
    syncParaText(res.text, true);
  }

  $effect(() => {
    const first = chapters[0];
    if (first && selectedId === first.id && first.text === null && !loadingSection) {
      selectChapter(first);
    }
  });

  function onTextInput(value) {
    if (!selected) return;
    selected.text = value;
    selected.edited = selected.origText === null ? true : value !== selected.origText;
    syncParaText(value, false);
  }

  function revertText() {
    if (!selected || selected.origText === null) return;
    selected.text = selected.origText;
    selected.edited = false;
    syncParaText(selected.origText, true);
  }

  // ---- siralama ve icindekiler islemleri (tamamen anlik)
  function move(index, delta) {
    const next = index + delta;
    if (next < 0 || next >= chapters.length) return;
    const item = chapters[index];
    chapters.splice(index, 1);
    chapters.splice(next, 0, item);
  }

  function toggleLevel(chapter) {
    chapter.level = chapter.level ? 0 : 1;
  }

  function toggleToc(chapter) {
    chapter.in_toc = !chapter.in_toc;
  }

  async function mergeUp(index) {
    if (index === 0) return;
    const prev = chapters[index - 1];
    const curr = chapters[index];
    const ok = await confirm({
      title: 'Önceki bölümle birleştir',
      message: `"${curr.title}" bölümü "${prev.title}" bölümünün sonuna eklensin mi?`,
      ok: 'Birleştir',
    });
    if (!ok) return;
    // Iki bolumden biri duzenlendiyse metinlerini birlestir; ikisi de duzenlenmediyse kaynak XHTML'ler arka ucta birlesir.
    if (prev.edited || curr.edited) {
      if (prev.text === null && prev.sources.length) {
        const r = await act('epub_edit_section', session.path, prev.sources);
        if (!r) return;
        prev.text = r.text;
      }
      if (curr.text === null && curr.sources.length) {
        const r = await act('epub_edit_section', session.path, curr.sources);
        if (!r) return;
        curr.text = r.text;
      }
      prev.text = [prev.text ?? '', curr.text ?? ''].filter(Boolean).join('\n\n');
      prev.edited = true;
    } else {
      prev.sources = [...prev.sources, ...curr.sources];
      prev.text = null;
      prev.origText = null;
    }
    prev.has_rich = prev.has_rich || curr.has_rich;
    chapters.splice(index, 1);
    if (selectedId === curr.id || selectedId === prev.id) selectChapter(prev);
  }

  async function removeChapter(index) {
    if (chapters.length <= 1) return;
    const curr = chapters[index];
    const ok = await confirm({
      title: 'Bölümü sil',
      message: `"${curr.title}" bölümü EPUB'dan çıkarılsın mı?`,
      ok: 'Sil', danger: true,
    });
    if (!ok) return;
    chapters.splice(index, 1);
    if (selectedId === curr.id) {
      const next = chapters[Math.min(index, chapters.length - 1)];
      if (next) selectChapter(next);
    }
  }

  async function splitAt(ordinal) {
    if (!selected || ordinal <= 0) return;
    const paras = splitParagraphs(selected.text);
    if (ordinal >= paras.length) return;
    const candidate = paras[ordinal];
    const title = await prompt({
      title: 'Buradan yeni bölüm başlat',
      message: 'Seçilen paragraf ve devamı yeni bir bölüm olur. Yeni bölüm adı:',
      value: candidate.length <= 60 ? candidate : '',
      ok: 'Bölümü ayır',
      placeholder: 'ör. Bölüm 2',
    });
    if (title === null || !title.trim()) return;
    const before = paras.slice(0, ordinal).join('\n\n');
    const after = paras.slice(ordinal).join('\n\n');
    selected.text = before;
    selected.edited = true;
    const created = {
      id: `split_${nextSplitId++}`,
      sources: [],
      title: title.trim(),
      level: selected.level,
      in_toc: true,
      has_rich: false,
      preview: candidate.slice(0, 140),
      edited: true,
      text: after,
      origText: null,
    };
    chapters.splice(selectedIndex + 1, 0, created);
    selectedId = created.id;
    syncParaText(created.text, true);
  }

  // ---- kaydetme
  function payload() {
    return {
      title: meta.title,
      author: meta.author,
      language: meta.language,
      chapters: chapters.map((c) => ({
        title: c.title,
        level: c.level,
        in_toc: c.in_toc,
        sources: c.sources,
        edited: c.edited,
        text: c.edited ? (c.text ?? '') : null,
      })),
    };
  }

  function resetFrom(updated) {
    summary = updated;
    meta = { title: updated.title, author: updated.author, language: updated.language };
    const prevIdx = Math.max(0, selectedIndex);
    chapters = makeChapters(updated.chapters);
    savedSig = signature();
    const target = chapters[Math.min(prevIdx, chapters.length - 1)];
    if (target) selectChapter(target);
  }

  async function save(andOpen = false) {
    if (chapters.some((c) => !c.title.trim())) {
      toast('Boş bölüm adı olamaz.', 'error');
      return;
    }
    busy = true;
    const res = await act('epub_edit_save', session.path, payload()).finally(() => (busy = false));
    if (!res) return;
    if (andOpen) {
      await finishEpubEditor(res);
      return;
    }
    if (res.book_id && app.reading.book?.id === res.book_id) {
      const fresh = await act('reader_open', res.book_id);
      if (fresh) app.reading = { book: fresh, section: fresh.position.section, offset: fresh.position.offset, percent: fresh.percent };
    }
    resetFrom(res.summary);
    toast('EPUB kaydedildi.', 'ok');
  }

  async function close() {
    if (dirty && !(await confirm({
      title: 'Kaydedilmemiş değişiklikler',
      message: 'Kaydedilmemiş değişiklikler var. Düzenleyiciden çıkmak istiyor musunuz?',
      ok: 'Kaydetmeden çık', cancel: 'Vazgeç', danger: true,
    }))) return;
    closeEpubEditor();
  }

  async function switchToPdfReview() {
    if (!summary.pdf_path) return;
    if (dirty && !(await confirm({
      title: 'Kaydedilmemiş değişiklikler',
      message: 'EPUB düzenleyicisindeki kaydedilmemiş değişiklikler bırakılıp PDF gözden geçirmeye geçilsin mi?',
      ok: 'Geç', cancel: 'Vazgeç',
    }))) return;
    openPdfReview(summary.pdf_path, session.target || 'reading');
  }
</script>

<section class="page">
  <div class="page-head">
    <button class="icon-btn" title="Düzenleyiciden çık" aria-label="Düzenleyiciden çık" onclick={close}><Icon name="back" size={18} /></button>
    <h1 class="ellipsis" title={summary.path}>EPUB düzenle</h1>
    <input class="field meta" bind:value={meta.title} placeholder="Kitap adı" title="Kitap adı" aria-label="Kitap adı" />
    <input class="field meta small" bind:value={meta.author} placeholder="Yazar" title="Yazar" aria-label="Yazar" />
    <select class="field lang" bind:value={meta.language} title="Kitabın dili" aria-label="Kitabın dili">
      {#each languageChoices as l}<option value={l.code}>{l.label}</option>{/each}
    </select>
    <span class="grow"></span>
    {#if dirty}<span class="unsaved">Kaydedilmemiş değişiklik</span>{/if}
    {#if summary.has_pdf_work && summary.pdf_path}
      <button class="btn ghost" disabled={busy} onclick={switchToPdfReview} title="Bu kitabın PDF OCR kaynaklarını ve sayfa sınırlarını gözden geçir">
        <Icon name="fileText" size={15} />PDF gözden geçir
      </button>
    {/if}
    <button class="btn" disabled={busy || !dirty} onclick={() => save(false)}><Icon name={busy ? 'loader' : 'check'} size={15} spin={busy} />Kaydet</button>
    <button class="btn primary" disabled={busy} onclick={() => save(true)}><Icon name={busy ? 'loader' : 'book'} size={15} spin={busy} />Kaydet ve oku</button>
  </div>

  <div class="editor-grid">
    <aside class="chapters card">
      <div class="head">İçindekiler ve Bölümler <small>{chapters.length}</small></div>
      <div class="list">
        {#each chapters as chapter, index (chapter.id)}
          <div class="ch" class:on={chapter.id === selectedId} class:sub={chapter.level === 1} class:hidden-toc={!chapter.in_toc}>
            <button class="num-btn" title="Bölümü aç ({index + 1})" aria-label="{index + 1}. bölüm: {chapter.title}" onclick={() => selectChapter(chapter)}>
              {index + 1}
            </button>
            <input class="name" bind:value={chapter.title} onfocus={() => selectChapter(chapter)} aria-label="Bölüm adı" />
            {#if chapter.edited}<span class="dot-edit" title="Metin düzenlendi"></span>{/if}
            <button class="icon-btn sm" title="Yukarı taşı" aria-label="Yukarı taşı" disabled={index === 0} onclick={() => move(index, -1)}>
              <Icon name="up" size={13} />
            </button>
            <button class="icon-btn sm" title="Aşağı taşı" aria-label="Aşağı taşı" disabled={index === chapters.length - 1} onclick={() => move(index, 1)}>
              <Icon name="down" size={13} />
            </button>
            <button class="icon-btn sm" title={chapter.level ? 'Üst düzeye al (kısım)' : 'Önceki kısmın altına al'} aria-label={chapter.level ? 'Üst düzeye al' : 'Alt bölüm yap'} onclick={() => toggleLevel(chapter)}>
              <Icon name={chapter.level ? 'back' : 'forward'} size={13} />
            </button>
            <button class="icon-btn sm" class:off={!chapter.in_toc} title={chapter.in_toc ? "İçindekiler'de görünüyor (gizlemek için tıklayın)" : "İçindekiler'de gizli (göstermek için tıklayın)"} aria-label={chapter.in_toc ? "İçindekiler'den gizle" : "İçindekiler'de göster"} onclick={() => toggleToc(chapter)}>
              <Icon name="eye" size={13} />
            </button>
            <button class="icon-btn sm" title="Önceki bölümle birleştir" aria-label="Önceki bölümle birleştir" disabled={index === 0} onclick={() => mergeUp(index)}>
              <Icon name="arrowUp" size={13} />
            </button>
            <button class="icon-btn sm" title="Bölümü sil" aria-label="Bölümü sil" disabled={chapters.length <= 1} onclick={() => removeChapter(index)}>
              <Icon name="trash" size={13} />
            </button>
          </div>
        {/each}
      </div>
      <div class="foot-note">Yalnızca ad, sıra, düzey ve içindekiler değiştiğinde bölümlerin özgün biçimi ve görselleri korunur.</div>
    </aside>

    <div class="content card">
      {#if selected}
        <div class="head">
          <span class="ellipsis">{selected.title || 'Adsız bölüm'}</span>
          {#if selected.edited}<span class="badge accent">Metin düzenlendi</span>{/if}
          {#if loadingSection}<Icon name="loader" size={14} spin={true} />{/if}
          <span class="grow"></span>
          {#if selected.edited && selected.origText !== null}
            <button class="btn sm ghost" onclick={revertText} title="Bu bölümdeki metin değişikliklerini geri al">Orijinale dön</button>
          {/if}
        </div>
        {#if selected.has_rich}
          <div class="rich-note">
            <Icon name="info" size={14} />
            <span>Bu bölümde resim veya tablo bulunuyor. Yalnızca bölüm başlığını, sırasını veya düzeyini değiştirirseniz özgün içerik korunur; metni düzenlerseniz sade metin olarak kaydedilir.</span>
          </div>
        {/if}
        {#if loadingSection && selected.text === null}
          <div class="empty pad">Bölüm yükleniyor…</div>
        {:else}
          <textarea
            class="field text selectable"
            value={currentText}
            oninput={(e) => onTextInput(e.currentTarget.value)}
            spellcheck="false"
            aria-label="Bölüm metni"
          ></textarea>
          <div class="head">Bu bölümdeki paragraflar <small>{currentParagraphs.length} paragraf · yeni bölüm ayırmak için</small></div>
          <div class="paras">
            {#each currentParagraphs as para, i}
              <div class="para">
                <span class="pidx">{i + 1}</span>
                <span class="ptext">{para}</span>
                {#if i > 0}
                  <button class="btn sm ghost" onclick={() => splitAt(i)}><Icon name="scissors" size={13} />Buradan böl</button>
                {/if}
              </div>
            {:else}
              <div class="empty">Bu bölümde metin yok.</div>
            {/each}
          </div>
        {/if}
      {:else}
        <div class="empty pad">Düzenlemek için soldan bir bölüm seçin.</div>
      {/if}
    </div>
  </div>
</section>

<style>
  .page-head h1 { margin-right: 6px; flex: none; }
  .meta { width: 220px; }
  .meta.small { width: 160px; }
  .lang { width: 115px; }
  .grow { flex: 1; }
  .unsaved { color: var(--accent); font-size: 12px; font-weight: 600; }
  .editor-grid { flex: 1; min-height: 0; display: grid; grid-template-columns: 420px minmax(0, 1fr); gap: 14px; padding: 0 32px 24px; }
  .card { min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
  .head { display: flex; align-items: center; gap: 8px; padding: 12px 14px 8px; font-weight: 700; font-size: 13px; }
  .head small { color: var(--dim); font-weight: 500; }
  .list { flex: 1; overflow: auto; padding: 0 8px 8px; min-height: 0; }
  .ch { display: flex; align-items: center; gap: 2px; padding: 2px 4px; border-radius: 8px; }
  .ch.sub { padding-left: 20px; }
  .ch.on { background: var(--surface); }
  .ch.hidden-toc .name { color: var(--dim); }
  .num-btn { width: 28px; flex: none; font-size: 11px; color: var(--dim); text-align: right; padding: 4px 5px; border-radius: 6px; }
  .num-btn:hover { color: var(--accent); }
  .name { flex: 1; min-width: 0; background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 5px 6px; color: var(--text); font: inherit; font-size: 13px; }
  .name:hover { border-color: var(--outline); }
  .name:focus { outline: 0; border-color: var(--accent); background: var(--window); }
  .dot-edit { width: 6px; height: 6px; border-radius: 50%; background: var(--accent); flex: none; margin: 0 2px; }
  .icon-btn.off { opacity: .4; }
  .foot-note { padding: 8px 12px; border-top: 1px solid var(--outline); font-size: 11px; color: var(--dim); line-height: 1.45; }
  .rich-note { display: flex; align-items: flex-start; gap: 8px; margin: 0 12px 8px; padding: 8px 10px; border-radius: 8px;
    background: color-mix(in srgb, var(--accent) 10%, transparent); font-size: 12px; color: var(--secondary); line-height: 1.45; }
  .text { flex: 1.4; min-height: 200px; margin: 0 12px; resize: none; font: 13px/1.6 var(--sans); }
  .paras { flex: 1; overflow: auto; padding: 0 12px 12px; display: flex; flex-direction: column; gap: 4px; min-height: 0; }
  .para { display: flex; align-items: center; gap: 8px; padding: 5px 8px; border-radius: 8px; background: var(--surface); font-size: 12px; }
  .pidx { min-width: 24px; color: var(--dim); font-size: 11px; text-align: right; flex: none; }
  .ptext { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--secondary); }
  .para .btn { flex: none; }
  .empty { color: var(--dim); font-size: 13px; padding: 12px; text-align: center; }
  .empty.pad { padding: 36px; }
  @media (max-width: 1150px) { .editor-grid { grid-template-columns: 1fr; } .chapters { max-height: 45vh; } }
</style>
