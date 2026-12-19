<script>
  import Icon from '../lib/Icon.svelte';
  import BookCover from '../components/BookCover.svelte';
  import { app, act, openPdfImport, openPdfReview, openEpubEditor, toast, refreshEmotionBooks, refreshCastBooks } from '../lib/state.svelte.js';
  import { confirm, choose } from '../lib/confirm.svelte.js';
  import { bookSections } from '../lib/emotions.js';

  let { onopen } = $props();
  let menu = $state(null);

  const recent = $derived(app.shelf.find((b) => b.opened && b.exists && b.percent < 100) ?? null);

  async function add() {
    const result = await act('shelf_add');
    if (result) app.shelf = result.books;
    if (result?.errors?.length) toast(result.errors.join(' · '), 'error');
  }

  // F242: kitabin hazirlanmis sesleri, etiketleri, karakterleri ... kimligiyle ayri durur; varsa birlikte silinmesi
  // sorulur (yalnizca kaldirilirsa ayni dosya yeniden eklenince geri gelir; sonradan Ayarlar > Gelismis > Temizlik)
  const mb = (bytes) => `${Math.max(0.1, bytes / 1e6).toLocaleString('tr-TR', { maximumFractionDigits: 1 })} MB`;
  async function remove(book) {
    menu = null;
    const parts = (await act('shelf_book_data', book.id)) ?? [];
    let mode;
    if (!parts.length) {
      mode = (await confirm({
        title: 'Kitaplıktan kaldır',
        message: `"${book.title}" kitaplıktan kaldırılsın mı? Dosyanın kendisi silinmez; okuma konumu ve yer imleri silinir.`,
        ok: 'Kaldır', cancel: 'Vazgeç',
      })) ? 'only' : null;
    } else {
      const total = parts.reduce((sum, part) => sum + part.bytes, 0);
      mode = await choose({
        title: 'Kitaplıktan kaldır',
        message: `"${book.title}" kitaplıktan kaldırılsın mı? Dosyanın kendisi silinmez; okuma konumu ve yer imleri silinir.\n` +
          `Bu kitap için kaydedilenler: ${parts.map((p) => `${p.label} (${mb(p.bytes)})`).join(', ')}.`,
        options: [
          { value: 'only', label: 'Yalnızca kitaplıktan kaldır',
            hint: 'Kayıtlar kalır; aynı dosyayı yeniden eklerseniz hepsi geri gelir. Sonradan Ayarlar → Gelişmiş → Temizlik\'ten silinebilir.' },
          { value: 'data', label: `Kitaplıktan kaldır ve kayıtlarını sil (${mb(total)})`,
            hint: 'Hazırlanmış sesler (ücretli bulut sesleri dahil) ve diğer kayıtlar geri alınamaz biçimde silinir.' },
        ],
        ok: 'Kaldır',
      });
    }
    if (!mode) return;
    const books = await act(mode === 'data' ? 'shelf_remove_with_data' : 'shelf_remove', book.id);
    if (!books) return;
    app.shelf = books;
    toast(mode === 'data' ? 'Kitap kayıtlarıyla birlikte kaldırıldı.' : 'Kitap kaldırıldı.');
    if (mode === 'data') { refreshEmotionBooks(); refreshCastBooks(); }
  }

  // F170: Drama 3 duygu etiketleri butun kitap icin bir kez olusturulur; okuyucu Drama 3 ile okurken bu etiketli
  // surumu kullanir. Kitaplikta tek kitap kalir, etiketler APP_DIR/duygu-etiketleri altinda saklanir.
  const tagged = (book) => app.emotionBooks.includes(book.id);

  // F238: yarim kalan etiketleme ara kayittan surer (yontem ara kayittaki)
  const partial = (book) => app.emotionPartials[book.id] ?? null;
  const partialLabel = (p) => (p.total ? ` (%${Math.floor((100 * p.done) / p.total)})` : '');

  async function startEmotions(book, method, resume = false) {
    app.emotionJob = { book: book.id, title: book.title, done: 0, total: 0, reading: true };
    let sections;
    try {
      sections = await bookSections(book.id, app.ttsPrefs.split ?? {});
    } catch (error) {
      app.emotionJob = null;
      toast(String(error?.message ?? error), 'error');
      return;
    }
    const result = await act('tts_emotions_create', book.id, sections, method, book.title, resume);
    if (!result?.started) app.emotionJob = null;
    else if (app.emotionJob?.reading) app.emotionJob = { book: book.id, title: book.title, done: 0, total: result.total };
  }

  function resumeEmotions(book) {
    menu = null;
    if (app.emotionJob) { toast('Başka bir kitabın duygu etiketleri oluşturuluyor.'); return; }
    startEmotions(book, partial(book)?.method || 'llm', true);
  }

  async function createEmotions(book) {
    menu = null;
    if (app.emotionJob) { toast('Başka bir kitabın duygu etiketleri oluşturuluyor.'); return; }
    if (partial(book)) {
      const yes = await confirm({ title: 'Baştan etiketle',
        message: `"${book.title}" için yarım kalan bir etiketleme var${partialLabel(partial(book))}. Baştan oluşturulursa ` +
          'yarım kalan kısım silinir. Devam edilsin mi?', ok: 'Baştan oluştur', cancel: 'Vazgeç' });
      if (!yes) return;
    }
    const catalog = await act('tts_emotion_catalog');
    if (!catalog) return;
    // F187: serbest yonergede model katalogla sinirli degil; secili etiketler yalnizca kelime listesi icin
    const free = catalog.style !== 'catalog';
    if (!catalog.allowed.length && !free) { toast("Ayarlar → Ses'te Drama 3 için en az bir duygu etiketi seçin.", 'error'); return; }
    const count = catalog.allowed.length;
    const words = `Dil modeli kullanılmaz. Anlatıcıdaki "gülerek", "fısıldadı" gibi kalıplar Ayarlar → Ses'te seçtiğiniz ` +
      `${count} etiketten karşılığına çevrilir ("gülerek" → [laughs]); yeni yönerge üretilmez. Hızlıdır.`;
    const method = await choose({
      title: tagged(book) ? 'Duygu etiketlerini yeniden oluştur' : 'Duygu etiketleri oluştur',
      message: `"${book.title}" kitabının konuşmalarına Fish Audio Drama 3 ile okurken kullanılacak yönergeler eklenir. ` +
        'Okuyucudaki metin değişmez. İki yöntem var:',
      options: [
        { value: 'llm', label: 'Dil modeliyle',
          hint: (free
            ? 'Model sahneye bakıp konuşmaya kendi yönergesini yazar, listeyle sınırlı değildir: Türkçe ön ek ([titrek bir ' +
              'sesle]), cümle ortasında ses ya da duraklama ([derin bir nefes alır]), birkaç kelimeyi saran çift etiket ' +
              '(<whisper>…</whisper>). Modelin dokunmadığı konuşmada anlatıcıda açık ipucu varsa kelime listesinin etiketi kalır.'
            : `Model yalnızca seçtiğiniz ${count} etiketten birini konuşmanın başına koyar (Ayarlar → Ses → "Yalnızca ` +
              'katalog"): ' + catalog.allowed.join(' ') + '.') +
            " Ayarlar → Modeller'deki sohbet modeli kullanılır; bu sırada ses motoru durdurulur, bitince model boşaltılır." },
        { value: 'words', label: 'Yalnızca kelime listesiyle', hint: words },
      ],
      ok: 'Oluştur',
    });
    if (!method) return;
    await startEmotions(book, method);
  }

  async function removeEmotions(book) {
    menu = null;
    const yes = await confirm({ title: 'Duygu etiketlerini sil', message: `"${book.title}" kitabının duygu etiketleri silinsin mi?`,
      ok: 'Sil', cancel: 'Vazgeç', danger: true });
    if (!yes) return;
    if (await act('tts_emotions_clear', book.id)) { await refreshEmotionBooks(); toast('Duygu etiketleri silindi.'); }
  }

  async function showEmotions(book) {
    menu = null;
    const result = await act('tts_emotions_info', book.id, book.language || 'tr');
    if (result?.info?.text) act('reveal', result.info.text);
  }

  // F239 (deneysel): cok sesli sesli kitap. Dil modeli konusmalari karakterlere atar (butun kitap icin bir kez),
  // sesler 'Karakter sesleri' penceresinde secilir.
  const cast = (book) => app.castBooks.includes(book.id);
  const castPartial = (book) => app.castPartials[book.id] ?? null;

  async function startCast(book, resume = false) {
    menu = null;
    if (app.castJob) { toast('Başka bir kitabın karakter ataması sürüyor.'); return; }
    if (!resume) {
      const yes = await confirm({
        title: cast(book) ? 'Karakterleri yeniden ata' : 'Karakter seslerini belirle (deneysel)',
        message: `"${book.title}" kitabındaki konuşmaların kime ait olduğunu dil modeli tahmin eder; sonra her karaktere ` +
          'ayrı bir ses seçebilirsiniz. Model yanılabilir: konuşanı bilinmeyen satırlar anlatıcının sesiyle okunur. ' +
          "Ayarlar → Modeller'deki sohbet modeli kullanılır; yerel modelde bu sırada ses motoru durdurulur." +
          (cast(book) ? ' Mevcut atama yenilenir; seçtiğiniz sesler aynı adlı karakterlerde kalır.' : '')
          + (castPartial(book) ? ' Yarım kalan atama silinir.' : ''),
        ok: 'Başlat', cancel: 'Vazgeç' });
      if (!yes) return;
    }
    app.castJob = { book: book.id, title: book.title, done: 0, total: 0, reading: true };
    let sections;
    try {
      sections = await bookSections(book.id, app.ttsPrefs.split ?? {});
    } catch (error) {
      app.castJob = null;
      toast(String(error?.message ?? error), 'error');
      return;
    }
    const result = await act('tts_cast_create', book.id, sections, book.title, resume);
    if (!result?.started) app.castJob = null;
    else if (app.castJob?.reading) app.castJob = { book: book.id, title: book.title, done: 0, total: result.total };
  }

  function openCast(book) {
    menu = null;
    app.castModal = { book: book.id, title: book.title, language: book.language || 'tr' };
  }

  async function removeCast(book) {
    menu = null;
    const yes = await confirm({ title: 'Karakter atamasını sil', message: `"${book.title}" kitabının karakter ataması ve ses seçimleri silinsin mi?`,
      ok: 'Sil', cancel: 'Vazgeç', danger: true });
    if (!yes) return;
    if (await act('tts_cast_clear', book.id)) { await refreshCastBooks(); toast('Karakter ataması silindi.'); }
  }

  function open(book) {
    if (!book.exists) { toast('Kitap dosyası bulunamadı: ' + book.path, 'error'); return; }
    onopen(book);
  }

  // F197: kitap gorselleri penceresi (plan, gozden gecirme, uretim)
  const illustrated = (book) => Boolean(app.artBooks[book.id]?.images);
  function openArt(book) {
    menu = null;
    app.artModal = { book: book.id, title: book.title };
  }

  const progressLabel = (b) => (!b.exists ? 'Dosya bulunamadı' : b.percent >= 100 ? 'Bitti' : b.percent ? `%${Math.round(b.percent)} okundu` : 'Yeni')
    + (tagged(b) ? ' · duygu etiketli' : '') + (cast(b) ? ' · çok sesli' : '') + (illustrated(b) ? ' · görselli' : '');
</script>

<svelte:window onclick={() => (menu = null)} />

<section class="page">
  <div class="page-head">
    <h1>Okuma</h1>
    <button class="btn" onclick={() => openEpubEditor(null, 'reading')} title="Mevcut bir EPUB dosyasının içindekilerini, bölüm sırasını ve metnini düzenle"><Icon name="pencil" size={16} />EPUB düzenle</button>
    <button class="btn" onclick={() => openPdfImport(null, 'reading')} title="PDF'yi (taranmış ya da metinli) okuyup EPUB kitap yapar"><Icon name="fileText" size={16} />PDF'den kitap</button>
    <button class="btn primary" onclick={add}><Icon name="plus" size={16} />Kitap ekle</button>
  </div>

  <div class="page-body scroll">
    {#if recent}
      <div class="hero card">
        <div class="hc"><BookCover book={recent} /></div>
        <div class="hm">
          <div class="k">Okumaya devam et</div>
          <div class="t">{recent.title}</div>
          <div class="s">{[recent.author, `%${Math.round(recent.percent)} okundu`].filter(Boolean).join(' · ')}</div>
          <div class="track"><i style:width="{recent.percent}%"></i></div>
          <button class="btn primary" onclick={() => open(recent)}><Icon name="book" />Devam et</button>
        </div>
      </div>
    {/if}

    <h2>Kitaplığım <small>{app.shelf.length || ''}</small></h2>
    <div class="shelf">
      {#each app.shelf as book (book.id)}
        <button class="bk" class:missing={!book.exists} onclick={() => open(book)} title={book.path}
          oncontextmenu={(e) => { e.preventDefault(); menu = { x: e.clientX, y: e.clientY, book }; }}>
          <BookCover {book} />
          <span class="t">{book.title}</span>
          <span class="s">{progressLabel(book)}</span>
          <span class="p"><i style:width="{book.percent}%"></i></span>
          <span class="x" role="presentation" title="Kitaplıktan kaldır" onclick={(e) => { e.stopPropagation(); remove(book); }}><Icon name="x" size={14} /></span>
        </button>
      {/each}
      <button class="drop" onclick={add}>
        <Icon name="plus" size={28} />
        <span>EPUB ekleyin</span>
        <small>ya da pencereye sürükleyip bırakın</small>
      </button>
    </div>
  </div>
</section>

{#if menu}
  <div class="menu" style:left="{menu.x}px" style:top="{menu.y}px">
    <button onclick={() => open(menu.book)}><Icon name="book" size={15} />Aç</button>
    <button disabled={!menu.book.exists} onclick={() => { const p = menu.book.path; menu = null; openEpubEditor(p, 'reading'); }}>
      <Icon name="pencil" size={15} />EPUB'ı düzenle</button>
    {#if menu.book.has_pdf_work}
      <button disabled={!menu.book.exists} onclick={() => { const p = menu.book.path; menu = null; openPdfReview(p, 'reading'); }}>
        <Icon name="fileText" size={15} />PDF gözden geçir</button>
    {/if}
    {#if app.emotionJob?.book === menu.book.id}
      <button onclick={() => { menu = null; act('tts_emotions_cancel'); }}><Icon name="stop" size={15} />Duygu etiketlemeyi durdur</button>
    {:else}
      {#if partial(menu.book)}
        <button disabled={!menu.book.exists || Boolean(app.emotionJob)} onclick={() => resumeEmotions(menu.book)}>
          <Icon name="play" size={15} />Duygu etiketlemeyi sürdür{partialLabel(partial(menu.book))}</button>
      {/if}
      <button disabled={!menu.book.exists || Boolean(app.emotionJob)} onclick={() => createEmotions(menu.book)}>
        <Icon name="sparkles" size={15} />{tagged(menu.book) ? 'Duygu etiketlerini yeniden oluştur' : 'Duygu etiketleri oluştur'}</button>
    {/if}
    {#if app.castJob?.book === menu.book.id}
      <button onclick={() => { menu = null; act('tts_cast_cancel'); }}><Icon name="stop" size={15} />Karakter atamasını durdur</button>
    {:else}
      {#if castPartial(menu.book)}
        <button disabled={!menu.book.exists || Boolean(app.castJob)} onclick={() => startCast(menu.book, true)}>
          <Icon name="play" size={15} />Karakter atamasını sürdür{partialLabel(castPartial(menu.book))}</button>
      {/if}
      <button disabled={!menu.book.exists || Boolean(app.castJob)} onclick={() => startCast(menu.book)}>
        <Icon name="users" size={15} />{cast(menu.book) ? 'Karakterleri yeniden ata (deneysel)' : 'Karakter seslerini belirle (deneysel)'}</button>
    {/if}
    {#if cast(menu.book)}
      <button onclick={() => openCast(menu.book)}><Icon name="users" size={15} />Karakter sesleri…</button>
    {/if}
    <button disabled={!menu.book.exists} onclick={() => openArt(menu.book)}>
      <Icon name="image" size={15} />{app.artBooks[menu.book.id] ? 'Kitap görselleri' : 'Kitap görselleri oluştur'}</button>
    {#if app.artJob?.book === menu.book.id}
      <button onclick={() => { menu = null; act('art_cancel'); }}><Icon name="stop" size={15} />Görsel işini durdur</button>
    {/if}
    {#if tagged(menu.book)}
      <button onclick={() => showEmotions(menu.book)}><Icon name="fileText" size={15} />Etiketli metni göster</button>
      <button onclick={() => removeEmotions(menu.book)}><Icon name="trash" size={15} />Duygu etiketlerini sil</button>
    {/if}
    {#if cast(menu.book)}
      <button onclick={() => removeCast(menu.book)}><Icon name="trash" size={15} />Karakter atamasını sil</button>
    {/if}
    <button onclick={() => remove(menu.book)}><Icon name="trash" size={15} />Kitaplıktan kaldır</button>
  </div>
{/if}

<style>
  .scroll { display: flex; flex-direction: column; gap: 22px; }

  .hero { display: flex; gap: 22px; align-items: center; padding: 20px; background: linear-gradient(120deg, color-mix(in srgb, var(--accent) 14%, var(--panel)), var(--panel) 70%); }
  .hc { width: 96px; flex: none; }
  .hm { flex: 1; min-width: 0; display: flex; flex-direction: column; align-items: flex-start; gap: 4px; }
  .k { font-size: 12px; font-weight: 600; color: var(--secondary); text-transform: uppercase; letter-spacing: .06em; }
  .hm .t { font-size: 24px; font-weight: 700; }
  .hm .s { color: var(--secondary); }
  .hm .track { width: min(360px, 100%); flex: none; margin: 8px 0 12px; }

  h2 { font-size: 20px; font-weight: 700; }
  h2 small { color: var(--dim); font-size: 14px; font-weight: 500; margin-left: 6px; }
  .shelf { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 18px; }
  .bk { display: flex; flex-direction: column; text-align: left; padding: 10px; border-radius: 12px; position: relative; min-width: 0; }
  .bk:hover { background: var(--surface); }
  .bk.missing { opacity: .5; }
  .bk .t { margin-top: 10px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .bk .s { color: var(--dim); font-size: 12px; }
  .bk .p { height: 3px; border-radius: 3px; background: var(--surface-active); margin-top: 8px; overflow: hidden; }
  .bk .p i { display: block; height: 100%; background: var(--accent); }
  .bk .x { position: absolute; top: 16px; right: 16px; width: 26px; height: 26px; border-radius: 50%; display: none; place-items: center;
    background: rgba(0, 0, 0, .65); color: #fff; }
  .bk:hover .x { display: grid; }
  .drop { border: 2px dashed var(--outline); border-radius: 12px; display: flex; flex-direction: column; align-items: center; justify-content: center;
    gap: 6px; color: var(--dim); aspect-ratio: 2 / 3; margin: 10px; font-size: 13px; text-align: center; padding: 12px; }
  .drop small { font-size: 11px; }
  .drop:hover { border-color: var(--accent); color: var(--accent); }

  .menu { position: fixed; z-index: 40; background: var(--overlay); border: 1px solid var(--outline); border-radius: 10px; padding: 4px; box-shadow: 0 8px 28px var(--shadow); }
  .menu button { display: flex; align-items: center; gap: 8px; padding: 8px 12px; border-radius: 7px; font-size: 13px; width: 100%; }
  .menu button:hover:not(:disabled) { background: var(--surface-hover); }
  .menu button:disabled { opacity: .5; }
</style>
