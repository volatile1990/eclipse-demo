'use strict';
const $ = id => document.getElementById(id);
let demos = [], state = null, filter = '', editing = false, query = '';
let version = 0, noticeId = null, editId = null, gridKey = '';
let browseStack = [];
let editBeq = 'auto';         // im Dialog gewählte BEQ-Zuordnung: 'auto', 'none' oder Katalogeintrag
let editDemo = null;
let cur = folderFromHash();   // aktuell geöffneter Ordner, '' = oberste Ebene

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  node.append(...children.filter(c => c != null && c !== false && c !== ''));
  return node;
}

async function api(url, body) {
  const res = await fetch(url, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || 'Das hat nicht geklappt.');
  return data;
}

let toastTimer;
function toast(text) {
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 6000);
}
const act = fn => async (...args) => { try { await fn(...args); } catch (e) { toast(e.message); } };
// Start, Pause, Nächste und Stopp: Ein zweiter Klick, solange der erste läuft, wird ignoriert
// (sonst startet ein Doppelklick zweimal oder überspringt eine Demo).
let commandBusy = false;
const command = fn => act(async (...args) => {
  if (commandBusy) return;
  commandBusy = true;
  document.body.classList.add('busy');
  try { await fn(...args); } finally { commandBusy = false; document.body.classList.remove('busy'); }
});

function fmt(sec) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0');
}
function parseTime(text, name) {
  text = text.trim();
  if (!text) return null;
  const parts = text.split(':').map(p => Number(p.replace(',', '.')));
  if (parts.length > 3 || parts.some(p => !Number.isFinite(p) || p < 0))
    throw new Error(name + ': bitte als Stunden:Minuten:Sekunden angeben, z. B. 1:12:30.');
  return parts.reduce((sum, p) => sum * 60 + p, 0);
}
const dB = v => (v > 0 ? '+' : '') + String(v).replace('.', ',').replace('-', '−') + ' dB';
const num = v => String(v).replace('.', ',').replace('-', '−');

// ------------------------------------------------------------- Kacheln
const inFolder = (d, f) => !f || d.folder === f || d.folder.startsWith(f + '/');
const sections = () => (state && state.sections) || [];
function sectionKind(folder) {
  const top = (folder || '').split('/')[0];
  const s = sections().find(s => s.label === top) || sections().find(s => s.label === '');
  return s ? s.kind : 'demo';
}
const filmContext = () => sectionKind(cur) === 'film' && (cur !== '' || sections().some(s => s.label === '' && s.kind === 'film'));
const here = () => demos.filter(d => d.folder === cur);
const beqOn = () => !!(state && state.beq.enabled);
const FILM_FILTERS = [['Mit BEQ', d => d.beq && d.beq !== 'none'], ['Ohne BEQ', d => !d.beq || d.beq === 'none'],
                      ['Ohne Messung', d => d.analysis.status !== 'ok']];
function categories() {
  if (filmContext()) return FILM_FILTERS.filter(f => beqOn() || !f[0].includes('BEQ')).map(f => f[0]);
  return [...new Set(here().map(d => d.category))];
}
function matchesFilter(d) {
  if (!filter) return true;
  const film = FILM_FILTERS.find(f => f[0] === filter);
  return film && filmContext() ? film[1](d) : d.category === filter;
}
function visible() {
  const q = query.trim().toLowerCase();
  const pool = q ? demos.filter(d => inFolder(d, cur)) : here();
  return pool.filter(d => matchesFilter(d) && (!q || d.title.toLowerCase().includes(q)));
}

// ------------------------------------------------------------- Ordner
function folderFromHash() {
  const h = location.hash.replace(/^#\/?/, '');
  return h ? h.split('/').map(decodeURIComponent).join('/') : '';
}
function openFolder(f) {
  const target = f ? '#/' + f.split('/').map(encodeURIComponent).join('/') : '#/';
  if (location.hash !== target) location.hash = target; else { cur = f; filter = ''; render(true); }
}
window.addEventListener('hashchange', () => {
  cur = folderFromHash(); filter = ''; query = ''; $('search').value = '';
  render(true); window.scrollTo(0, 0);
});

function subfolders() {
  const seen = new Map();
  for (const d of demos) {
    if (!inFolder(d, cur) || d.folder === cur) continue;
    const rest = cur ? d.folder.slice(cur.length + 1) : d.folder;
    const name = rest.split('/')[0];
    const path = cur ? cur + '/' + name : name;
    const entry = seen.get(path) || { name, path, count: 0, kind: sectionKind(path) };
    entry.count++;
    seen.set(path, entry);
  }
  const order = sections().map(s => s.label);
  return [...seen.values()].sort((a, b) => cur ? a.name.localeCompare(b.name, 'de', { numeric: true })
    : (order.indexOf(a.name) - order.indexOf(b.name)) || a.name.localeCompare(b.name, 'de'));
}

function renderCrumbs() {
  const nav = $('crumbs');
  if (!cur) { nav.hidden = true; nav.replaceChildren(); return; }
  const parts = cur.split('/');
  const items = [el('button', { class: 'back', onclick: () => openFolder(parts.slice(0, -1).join('/')) }, 'Zurück'),
                 el('button', { class: 'crumb-link', onclick: () => openFolder('') }, 'Start')];
  parts.forEach((name, i) => {
    items.push(el('span', { class: 'sep', 'aria-hidden': 'true' }, '›'));
    const path = parts.slice(0, i + 1).join('/');
    items.push(i === parts.length - 1
      ? el('span', { class: 'here', 'aria-current': 'page' }, name)
      : el('button', { class: 'crumb-link', onclick: () => openFolder(path) }, name));
  });
  nav.replaceChildren(...items);
  nav.hidden = false;
}

const FOLDER_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4.6l2 2h8.4A1.5 1.5 0 0 1 21 8.5v9A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z" fill="currentColor"/></svg>';
const FILM_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zm1 2v2h2V7zm0 4v2h2v-2zm0 4v2h2v-2zm12-8v2h2V7zm0 4v2h2v-2zm0 4v2h2v-2zM9 7v10h6V7z" fill="currentColor"/></svg>';
const online = () => !!(state && state.zidoo.online);

function renderFilters() {
  const cats = categories();
  if (filter && !cats.includes(filter)) filter = '';
  const chip = (label, value) => el('button', {
    'aria-pressed': String(filter === value), onclick: () => { filter = value; render(true); } }, label);
  const show = filmContext() ? cats.length > 0 : cats.length > 1;
  $('filters').replaceChildren(...(show ? [chip('Alle', ''), ...cats.map(c => chip(c, c))] : []));
  $('filters').hidden = !show;
  $('categories').replaceChildren(...[...new Set(demos.map(d => d.category))].map(c => el('option', { value: c })));
  const many = demos.filter(d => inFolder(d, cur)).length > 12;
  $('searchbar').hidden = !many && !query;
}

function span(d) {
  if (d.end) return fmt(d.start) + '–' + fmt(d.end);
  return d.start ? 'ab ' + fmt(d.start) : '';
}

// Lautstärken zeigt die Seite so, wie sie an die Storm gehen: mit persönlichem Ausgleich.
const volumeOffset = () => (state && state.settings.volumeOffset) || 0;

function volumeText(d) {
  if (d.volumeEffective == null) return '';
  return (d.volume == null ? '≈ ' : '') + dB(d.volumeEffective);
}

// Wäre der Titel ohne die höchste Lautstärke lauter?
function volumeCapped(d) {
  const raw = d.volume != null ? d.volume : d.volumeSuggested;
  return d.volumeEffective != null && raw != null && raw + volumeOffset() > d.volumeEffective + 0.25;
}

function filmMeta(d) {
  const a = d.analysis || {};
  const bits = [];
  if (beqOn()) {
    if (d.beq && d.beq !== 'none') bits.push(el('span', { class: 'badge' + (d.beq.missing ? ' warn' : ''),
      title: (d.beqManual ? 'Von Hand: ' : 'Automatisch: ') + describeBeq(d.beq) }, 'BEQ'));
  }
  if (d.preset) bits.push(el('span', {}, d.preset));
  const v = volumeText(d);
  if (v) bits.push(el('span', {}, v));
  else if (a.status === 'pending' && state && state.analysis.enabled) bits.push(el('span', {}, 'wird gemessen'));
  return bits;
}

function renderGrid() {
  const activeId = state && state.active ? state.active.id : '';
  const activeDemo = demos.find(d => d.id === activeId);
  const folderTiles = (filter || query) ? [] : subfolders().map(f => {
    const icon = el('span', { class: 'ficon' });
    icon.innerHTML = f.kind === 'film' && !cur ? FILM_ICON : FOLDER_ICON;
    const playing = activeDemo && inFolder(activeDemo, f.path);
    const unit = f.kind === 'film' ? (f.count === 1 ? 'Film' : 'Filme') : (f.count === 1 ? 'Datei' : 'Dateien');
    return el('div', { class: 'tile folder' + (playing ? ' active' : '') },
      el('button', { class: 'play', 'aria-label': 'Ordner ' + f.name + ' öffnen', onclick: () => openFolder(f.path) },
        icon,
        el('span', { class: 'title' }, f.name),
        el('span', { class: 'meta' },
          el('span', {}, f.count + ' ' + unit),
          playing && el('span', { class: 'now' }, 'Läuft'))));
  });
  const tiles = visible().map(d => {
    const isActive = d.id === activeId;
    const film = d.section === 'film';
    const sub = film ? (d.subtitle || (d.analysis && d.analysis.track) || '') : d.subtitle;
    const tile = el('div', { class: 'tile' + (isActive ? ' active' : '') + (film ? ' film' : '') },
      el('button', { class: 'play', onclick: act(() => editing ? openDemo(d)
                                                   : film ? confirmStart(d) : command(() => api('/api/play', { id: d.id }))()) },
        el('span', { class: 'title' }, d.title),
        sub && el('span', { class: 'subtitle' }, sub),
        el('span', { class: 'meta' },
          ...(film ? filmMeta(d) : [el('span', {}, d.category), span(d) && el('span', {}, span(d)),
                                    d.volume != null && el('span', {}, dB(d.volume))]),
          isActive && el('span', { class: 'now' }, 'Läuft'))));
    if (editing) tile.append(el('div', { class: 'tools' },
      !film && el('button', { 'aria-label': d.title + ' früher abspielen', onclick: act(() => move(d, -1)) }, 'Früher'),
      !film && el('button', { 'aria-label': d.title + ' später abspielen', onclick: act(() => move(d, 1)) }, 'Später'),
      el('button', { 'aria-label': d.title + ' bearbeiten', onclick: () => openDemo(d) }, 'Bearbeiten')));
    return tile;
  });
  tiles.unshift(...folderTiles);
  if (!tiles.length && (query || filter)) {
    tiles.push(el('div', { class: 'empty' }, el('p', {}, query ? 'Kein Titel passt zu „' + query + '“.' : 'Hier passt nichts zu dieser Auswahl.')));
  } else if (!demos.length && state) {
    const ok = state.media.ok;
    tiles.push(el('div', { class: 'empty' },
      el('h2', {}, ok ? 'Noch keine Dateien' : 'Medienordner nicht erreichbar'),
      el('p', {}, ok ? 'Lege Filme, Videos oder Musik in diese Freigabe. Sie erscheinen hier nach wenigen Sekunden:'
                     : 'Der Heimserver kann diesen Ordner gerade nicht lesen:'),
      el('p', { class: 'mono' }, state.media.label)));
  }
  $('grid').replaceChildren(...tiles);
}

function render(force) {
  const key = JSON.stringify([version, cur, filter, query, editing, state && state.active && state.active.id, !!state]);
  if (force || key !== gridKey) { gridKey = key; renderCrumbs(); renderFilters(); renderGrid(); }
  renderStatus();
  renderBar();
}

// ----------------------------------------------------- Status und Leiste
function renderStatus() {
  const z = state ? state.zidoo : null;
  let text = '', bannerText = '', link = null, action = null;
  if (state) {
    $('appName').textContent = state.name;
    document.title = state.name;
  }
  if (!state) {
    bannerText = 'Keine Verbindung zum Heimserver.';
  } else if (!z.configured) {
    bannerText = 'Für den Zidoo ist keine Adresse eingerichtet.';
  } else if (!z.online) {
    bannerText = 'Der Zidoo ist aus. Schalte das Kino in Home Assistant ein.';
    link = ['Kino-Controller öffnen', state.haUrl];
  } else if (!z.folder) {
    bannerText = z.searching ? 'Suche den Medienordner auf dem Zidoo …'
      : state.name + ' hat den Medienordner auf dem Zidoo noch nicht gefunden.';
    if (!z.searching) action = ['Ordner wählen', act(openBrowse)];
  } else {
    text = (z.model || 'Zidoo') + ' bereit';
  }
  $('status').textContent = text;
  $('banner').hidden = !bannerText;
  $('bannerText').textContent = bannerText;
  $('bannerLink').hidden = !link;
  if (link) { $('bannerLink').textContent = link[0]; $('bannerLink').href = link[1]; }
  $('bannerAction').hidden = !action;
  if (action) { $('bannerAction').textContent = action[0]; $('bannerAction').onclick = action[1]; }
  const demoHere = cur !== '' && sectionKind(cur) === 'demo' || (!cur && sections().length === 1 && sections()[0].kind === 'demo');
  const queue = demos.filter(d => d.section === 'demo' && inFolder(d, cur) && (!filter || d.category === filter));
  $('playAll').hidden = !demoHere;
  $('playAll').disabled = !queue.length || !online() || !z.folder;
  $('playAll').textContent = filter ? filter + ' abspielen' : cur ? 'Ordner abspielen' : 'Alle abspielen';
}

const progress = $('barProgress');
new ResizeObserver(() => {
  document.documentElement.style.setProperty('--player-height', $('bar').offsetHeight + 'px');
}).observe($('bar'));
let drag = null, pendingSeek = null;
let seekQueue = Promise.resolve();

function shownPosition(seek) {
  if (drag?.token === seek.token) return drag.positionMs;
  if (pendingSeek?.token === seek.token) return pendingSeek.positionMs;
  return state.playing.position;
}

function renderBar() {
  const p = online() ? state.playing : null;
  const a = state ? state.active : null;
  const seek = state?.seek;
  const prep = state ? state.preparing : '';
  $('bar').hidden = !p && !a && !prep;
  if (!p && !a && !prep) return;
  const demo = a && demos.find(d => d.id === a.id);
  let title = demo ? demo.title : (p ? p.title || 'Wiedergabe am Zidoo' : 'Startet …');
  if (a && a.count > 1) title = (a.index + 1) + ' von ' + a.count + ' · ' + title;
  $('barTitle').textContent = title;
  let time = prep || 'Startet …', seconds = 0, length = 0;
  if (p && !prep && (!a || a.phase === 'running')) {
    const from = seek ? seek.startMs : (a?.start || 0) * 1000;
    const to = seek ? seek.endMs : Math.min(p.duration, a?.end ? a.end * 1000 : p.duration);
    length = Math.max(0, (to - from) / 1000);
    const position = seek ? shownPosition(seek) : p.position;
    seconds = Math.max(0, Math.min(length, (position - from) / 1000));
    time = fmt(seconds) + ' / ' + fmt(length) + (p.state === 'paused' ? ' · pausiert' : '');
  }
  $('barTime').textContent = time;
  progress.max = Math.ceil(length) || 1;
  progress.value = seconds === length && length > 0 ? progress.max : Math.round(seconds);
  progress.setAttribute('aria-valuetext', fmt(seconds) + ' von ' + fmt(length));
  progress.style.setProperty('--played', (length ? seconds / length * 100 : 0) + '%');
  progress.disabled = $('barBack').disabled = $('barForward').disabled = !seek;
  $('barPause').textContent = p && p.state === 'paused' ? 'Weiter' : 'Pause';
  $('barPause').disabled = !p;
  $('barNext').hidden = !(a && a.index + 1 < a.count);
}

function sendSeek(seek, command) {
  const target = command.positionMs ?? (shownPosition(seek) + command.offsetMs);
  const pending = { token: seek.token, positionMs: Math.max(seek.startMs, Math.min(seek.endMs, target)) };
  pendingSeek = pending;
  renderBar();
  seekQueue = seekQueue.then(async () => {
    try {
      if (state?.seek?.token !== seek.token) return;
      const result = await api('/api/seek', { token: seek.token, ...command });
      if (state?.seek?.token === seek.token) state.playing.position = result.positionMs;
    } catch (e) {
      toast(e.message);
    } finally {
      if (pendingSeek === pending) {
        await poll();
        if (pendingSeek === pending) pendingSeek = null;
        renderBar();
      }
    }
  });
}

// Der native Regler übernimmt Tastatur und Bedienungshilfen. Beim Ziehen
// bleibt die Vorschau lokal, auch wenn zwischendurch ein Gerätestatus eintrifft.
function previewPointer(event) {
  const rect = progress.getBoundingClientRect();
  const thumb = parseFloat(getComputedStyle(progress).getPropertyValue('--thumb'));
  const fraction = Math.max(0, Math.min(1, (event.clientX - rect.left - thumb / 2) / (rect.width - thumb)));
  drag.positionMs = Math.round(drag.startMs + fraction * (drag.endMs - drag.startMs));
  renderBar();
}
progress.onpointerdown = event => {
  if (!event.isPrimary || event.button !== 0 || !state?.seek) return;
  event.preventDefault();
  progress.focus({ preventScroll: true });
  progress.setPointerCapture(event.pointerId);
  drag = { ...state.seek, pointerId: event.pointerId };
  previewPointer(event);
};
progress.onpointermove = event => {
  if (drag?.pointerId === event.pointerId && drag.token === state?.seek?.token) previewPointer(event);
};
progress.onpointerup = event => {
  if (drag?.pointerId !== event.pointerId) return;
  const gesture = drag;
  if (gesture.token === state?.seek?.token) previewPointer(event);
  drag = null;
  if (gesture.token === state?.seek?.token) sendSeek(state.seek, { positionMs: gesture.positionMs });
};
progress.onlostpointercapture = progress.onpointercancel = () => { drag = null; renderBar(); };
progress.onchange = () => {
  const seek = state?.seek;
  if (seek && !drag) sendSeek(seek, { positionMs: Math.min(seek.endMs, seek.startMs + progress.valueAsNumber * 1000) });
};
function jump(offsetMs) {
  if (state?.seek) sendSeek(state.seek, { offsetMs });
}
$('barBack').onclick = () => jump(-10000);
$('barForward').onclick = () => jump(10000);

// ----------------------------------------------------------- Bearbeiten
async function move(d, dir) { await api('/api/demos/move', { id: d.id, dir }); await poll(); }

function analysisText(d) {
  const a = d.analysis || {};
  if (a.status === 'pending') return state && state.analysis.enabled
    ? 'Noch nicht gemessen. Gemessen wird, wenn der Zidoo nichts abspielt.' : 'Die Pegelmessung ist ausgeschaltet.';
  if (a.status !== 'ok') return 'Messung nicht möglich: ' + (a.error || 'unbekannter Fehler');
  const parts = ['Tonspur: ' + (a.track || 'unbekannt')];
  let level = (a.method === 'center' ? 'Dialogpegel (Center) ' : 'Pegel der ganzen Spur ') + num(a.lufs) + ' LUFS';
  if (a.dialnorm != null) level += ', Dialnorm ' + num(a.dialnorm);
  parts.push(level);
  if (a.lra != null) parts.push('Dynamikumfang ' + num(a.lra) + ' LU');
  if (a.tracks && a.tracks.length > 1) parts.push(a.tracks.length + ' Tonspuren; gemessen wird die Standardspur');
  return parts.join(' · ');
}

function presetOptions(select, selected, emptyLabel) {
  const names = ((state && state.storm.presets) || []).map(p => p.name);
  if (selected && !names.includes(selected)) names.unshift(selected);
  select.replaceChildren(el('option', { value: '' }, emptyLabel),
    ...names.map(n => el('option', { value: n }, n)));
  select.value = selected || '';
}

function describeBeq(b) {
  const bits = [b.title + (b.year ? ' (' + b.year + ')' : '')];
  if (b.audioTypes && b.audioTypes.length) bits.push(b.audioTypes.join(', '));
  if (b.author) bits.push(b.author);
  if (b.edition) bits.push(b.edition);
  if (b.mv) bits.push('MV ' + (b.mv > 0 ? '+' : '') + num(b.mv) + ' dB');
  return bits.join(' · ');
}

function autoBeqText(d) {
  const a = d && d.beqAuto;
  if (!a || a.pending) return 'Automatisch: wird gerade ermittelt.';
  if (a.digest && d.beq && d.beq !== 'none' && !d.beqManual) return 'Automatisch: ' + describeBeq(d.beq) + '. ' + a.reason + '.';
  return 'Automatisch: kein BEQ (' + a.reason + ').';
}

function renderBeqChoice() {
  let text, entry = null;
  if (editBeq === 'auto') {
    text = autoBeqText(editDemo);
    if (editDemo && !editDemo.beqManual && editDemo.beq && editDemo.beq !== 'none') entry = editDemo.beq;
  } else if (editBeq === 'none') text = 'Von Hand: kein BEQ für diesen Titel.';
  else if (editBeq.missing) text = 'Von Hand zugeordnet war „' + (editBeq.title || editBeq.digest) + '“, der Eintrag steht aber nicht mehr im Katalog.';
  else { text = 'Von Hand: ' + describeBeq(editBeq); entry = editBeq; }
  if (entry && entry.warning) text += ' Hinweis des Autors: ' + entry.warning;
  $('beqCurrent').textContent = text;
  $('beqCurrent').className = entry && entry.warning ? 'warning' : '';
  $('beqClear').disabled = editBeq === 'auto';
}

async function beqSearch() {
  const q = $('beqQuery').value.trim();
  if (!q) { $('beqResults').replaceChildren(); return; }
  $('beqHint').textContent = 'Suche …';
  const data = await api('/api/beq/search?' + new URLSearchParams({ q, id: editId }));
  const hint = data.audioHint ? 'Die Standardspur dieser Datei entspricht im Katalog „' + data.audioHint + '“. ' : '';
  $('beqHint').textContent = data.results.length
    ? hint + 'BEQ-Filter gelten für die Tonspur, für die sie gemacht wurden; meist ist das die englische.'
    : 'Nichts gefunden. Katalog: ' + data.catalogue + '. Den englischen Originaltitel versuchen.';
  $('beqResults').replaceChildren(...data.results.map(r => el('li', {},
    el('button', { type: 'button', class: r.audioMatch ? 'match' : '', onclick: () => { editBeq = r; renderBeqChoice(); } },
      el('span', { class: 'rt' }, describeBeq(r)),
      r.warning && el('span', { class: 'warning' }, 'Hinweis: ' + r.warning),
      el('span', { class: 'rs' }, r.filters + ' Filter' + (r.audioMatch ? ' · passt zur Tonspur' : ''))))));
}

function openDemo(d) {
  editId = d.id;
  const film = d.section === 'film';
  const storm = state && state.storm.configured;
  $('demoHeading').textContent = film ? 'Film bearbeiten' : 'Demo bearbeiten';
  $('fFile').textContent = d.id;
  $('fTitle').value = d.title;
  $('fSubtitle').value = d.subtitle;
  $('fCategory').value = d.category;
  $('fStart').value = d.start ? fmt(d.start) : '';
  $('fEnd').value = d.end ? fmt(d.end) : '';
  $('demoMetaRow').hidden = film;
  $('demoTimeRow').hidden = $('demoTimeHint').hidden = film;
  $('soundSection').hidden = !(film || (d.analysis && d.analysis.status === 'ok'));
  $('fAnalysis').textContent = analysisText(d);
  const off = volumeOffset();
  $('fVolume').value = d.volume != null ? num(d.volume + off).replace('−', '-') : '';
  $('volumeRow').hidden = !storm;
  const auto = film && state.settings.autoVolume;
  const suggestion = film && d.volumeSuggested != null;
  $('volumeEmpty').textContent = auto && suggestion ? 'Vorschlag verwenden' : 'nicht ändern';
  $('useSuggestion').hidden = !suggestion;
  const notes = [];
  if (suggestion) notes.push('Vorschlag aus der Pegelmessung: ' + dB(d.volumeSuggested + off) + '.');
  if (off) notes.push('Alle Werte mit persönlichem Ausgleich (' + dB(off) + ').');
  if (volumeCapped(d)) notes.push('Beim Start begrenzt auf ' + dB(state.storm.maxVolume) + '.');
  $('fSuggestion').textContent = notes.join(' ');
  $('fSuggestion').hidden = !notes.length;
  $('useSuggestion').onclick = () => { $('fVolume').value = String(d.volumeSuggested + off); };
  $('presetRow').hidden = !storm;
  presetOptions($('fPreset'), d.preset, 'Nicht ändern');
  $('beqSection').hidden = !(film && beqOn());
  editDemo = d;
  editBeq = d.beqManual ? d.beq : 'auto';
  renderBeqChoice();
  $('beqQuery').value = d.title;
  $('beqResults').replaceChildren();
  $('beqHint').textContent = '';
  $('demoNext').hidden = !(film && beqOn());
  if (!$('demoDialog').open) $('demoDialog').showModal();
  if (film && beqOn() && !d.beq) act(beqSearch)();
}

function positionOfThisFile() {
  const p = online() ? state.playing : null;
  const name = editId.split('/').pop().toLowerCase();
  if (!p || p.path.replaceAll('\\', '/').split('/').pop().toLowerCase() !== name)
    throw new Error('Am Zidoo läuft gerade nicht diese Datei. Tippe auf „Anspielen“ und spule zur gewünschten Stelle.');
  return fmt(p.position / 1000);
}

async function saveDemo() {
  const volume = $('fVolume').value.trim().replace(',', '.').replace('−', '-');
  if (volume && !Number.isFinite(Number(volume))) throw new Error('Lautstärke: bitte eine Zahl in dB angeben, z. B. -25.');
  if (volume && !(Number(volume) >= -100 && Number(volume) <= 0)) throw new Error('Die Lautstärke muss zwischen −100 und 0 dB liegen.');
  const beq = editBeq === 'auto' || editBeq === 'none' ? editBeq : editBeq.digest;
  await api('/api/demos', {
    id: editId, title: $('fTitle').value, subtitle: $('fSubtitle').value, category: $('fCategory').value,
    start: parseTime($('fStart').value, 'Start') || 0, end: parseTime($('fEnd').value, 'Ende'),
    // Gespeichert wird der Wert ohne Ausgleich: Ändert sich der Ausgleich, wandern alle mit.
    volume: volume === '' ? null : Number(volume) - volumeOffset(), preset: $('fPreset').value || null, beq });
}

$('startNow').onclick = act(() => { $('fStart').value = positionOfThisFile(); });
$('endNow').onclick = act(() => { $('fEnd').value = positionOfThisFile(); });
$('demoTry').onclick = command(() => api('/api/play', { id: editId }));
$('demoCancel').onclick = () => $('demoDialog').close();
$('beqNone').onclick = () => { editBeq = 'none'; renderBeqChoice(); };
$('beqClear').onclick = () => { editBeq = 'auto'; renderBeqChoice(); };
$('beqSearch').onclick = act(beqSearch);
$('beqQuery').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); act(beqSearch)(); } });
$('analyseAgain').onclick = act(async () => {
  await api('/api/analyse', { id: editId });
  toast('Wird neu gemessen, sobald der Zidoo nichts abspielt.');
  await poll();
});
$('demoForm').onsubmit = act(async e => {
  e.preventDefault();
  await saveDemo();
  $('demoDialog').close();
  await poll();
});
$('demoNext').onclick = act(async () => {
  await saveDemo();
  await poll();
  const current = demos.find(d => d.id === editId);
  const list = demos.filter(d => d.section === 'film' && current && d.folder === current.folder);
  const start = list.findIndex(d => d.id === editId);
  const next = [...list.slice(start + 1), ...list.slice(0, Math.max(0, start))].find(d => !d.beq);
  if (next) openDemo(next); else { $('demoDialog').close(); toast('Alle Filme in diesem Ordner sind zugeordnet.'); }
});

// ------------------------------------------------ Sicherheitsabfrage Film

function startFacts(d) {
  const facts = [];
  const storm = state && state.storm.configured;
  const beq = beqOn() && d.beq && d.beq !== 'none' && !d.beq.missing ? d.beq : null;
  if (beqOn()) facts.push(['BEQ', beq ? describeBeq(beq) + (d.beqManual ? ' (von Hand)' : ' (automatisch)') : 'ohne BEQ']);
  if (storm) {
    const s = state.settings;
    let preset = 'wie gerade eingestellt';
    const beqPreset = beq && ((d.preset && (s.beqPresetFor || {})[d.preset.toLowerCase()]) || s.beqPreset);
    if (beq) preset = beqPreset || 'BEQ-Preset nicht gefunden (siehe Einstellungen)';
    else if (d.preset) preset = d.preset;
    else if (beqOn() && s.beqPreset)
      preset = 'unverändert; ist BEQ aktiv, zurück auf ' + (s.basePreset ? '„' + s.basePreset + '“' : 'das passende Preset ohne BEQ');
    facts.push(['Preset', preset]);
    let vol = 'unverändert';
    if (d.volumeEffective != null) {
      const why = [];
      if (d.volume == null) why.push('aus der Pegelmessung');
      if (volumeOffset()) why.push('mit Ausgleich ' + dB(volumeOffset()));
      if (volumeCapped(d)) why.push('begrenzt');
      vol = dB(d.volumeEffective) + (why.length ? ' (' + why.join(', ') + ')' : '');
    }
    facts.push(['Lautstärke', vol]);
  }
  if (d.start) facts.push(['Start bei', fmt(d.start)]);
  return facts;
}

function confirmStart(d) {
  $('startTitle').textContent = d.title;
  $('startFacts').replaceChildren(...startFacts(d).map(([k, v]) =>
    el('li', {}, el('span', { class: 'k' }, k), el('span', { class: 'v' }, v))));
  const np = online() ? state.playing : null;
  const same = np && np.path && np.path.replaceAll('\\', '/').split('/').pop().toLowerCase()
    === d.id.split('/').pop().toLowerCase();
  let warn = '';
  if (!online()) warn = 'Der Zidoo ist gerade nicht erreichbar.';
  else if (same) warn = 'Dieser Film läuft bereits. Starten beginnt ihn von vorn.';
  else if (np) warn = 'Läuft gerade: „' + (np.title || np.path.split('/').pop()) + '“. Das wird beendet.';
  $('startWarn').textContent = warn;
  $('startWarn').hidden = !warn;
  $('startGo').onclick = command(async () => {
    $('startDialog').close();
    await api('/api/play', { id: d.id });
  });
  $('startDialog').showModal();
  // Läuft schon etwas, liegt der Fokus auf „Abbrechen“: ein versehentliches Enter beendet nichts.
  (np ? $('startCancel') : $('startGo')).focus();
}
$('startCancel').onclick = () => $('startDialog').close();

// --------------------------------------------------------- Einstellungen
function fillSettings() {
  if (!state) return;
  const z = state.zidoo, s = state.settings, st = state.storm, an = state.analysis;
  $('sMedia').textContent = state.media.label;
  $('sZidoo').textContent = !z.configured ? 'Keine Adresse eingerichtet.'
    : z.online ? (z.model || 'Zidoo') + ' ist erreichbar.' : 'Der Zidoo ist gerade aus.';
  $('sFolder').textContent = z.folder || (z.searching ? 'wird gesucht …' : 'noch nicht gefunden');
  $('folderSearch').disabled = $('folderBrowse').disabled = !z.online || z.searching;

  $('sStormSection').hidden = $('sVolumeSection').hidden = !st.configured;
  if (st.configured) {
    const current = st.presets.find(p => p.id === st.current);
    let text = st.error ? st.error
      : st.presets.length ? st.presets.length + ' Presets gelesen' + (current ? ', aktiv: „' + current.name + '“' : '') + '.'
      : 'Presets noch nicht gelesen (die Storm muss eingeschaltet sein).';
    text += ' Höchstens ' + dB(st.maxVolume) + '.';
    if (st.last) text += ' Zuletzt eingestellt für „' + st.last.title + '“' + (st.last.beq ? ' mit BEQ' : '')
      + (st.last.volume != null ? ', ' + dB(st.last.volume) : '') + '.';
    $('sStorm').textContent = text;
  }
  $('sRemote').checked = s.applyOnRemote;
  $('sAutoVolume').checked = s.autoVolume;
  $('sDialnorm').checked = s.dialnorm;
  if (document.activeElement !== $('sBaseVolume')) $('sBaseVolume').value = num(s.baseVolume).replace('−', '-');
  if (document.activeElement !== $('sVolumeOffset')) $('sVolumeOffset').value = num(s.volumeOffset || 0).replace('−', '-');
  if (document.activeElement !== $('sMaxVolume')) $('sMaxVolume').value = num(st.maxVolume).replace('−', '-');
  const capped = demos.filter(d => d.section === 'film' && volumeCapped(d)).length;
  $('sOffsetHint').textContent = 'Der Ausgleich kommt auf jede Lautstärke, die die Startzentrale einstellt, '
    + 'eigene wie aus der Pegelmessung: −5 heißt alles 5 dB leiser. Danach gilt die höchste Lautstärke '
    + '(einstellbar bis ' + dB(st.hardMax) + ').'
    + (an.calibration ? '' : ' Ein Film mit durchschnittlichem Dialog läuft damit bei '
      + dB(Math.min(s.baseVolume + (s.volumeOffset || 0), st.maxVolume)) + '.')
    + (capped ? ' ' + capped + (capped === 1 ? ' Film stößt' : ' Filme stoßen') + ' an die höchste Lautstärke.' : '');
  $('sAnalysis').textContent = !an.enabled ? 'Die Pegelmessung ist ausgeschaltet.'
    : an.measured + ' von ' + an.total + ' Dateien gemessen' + (an.failed ? ', ' + an.failed + ' nicht messbar' : '')
      + (an.current ? '. Gerade: ' + an.current.split('/').pop() : '') + '. Gemessen wird nur, wenn der Zidoo nichts abspielt.';
  $('sCalibration').textContent = an.calibration
    ? 'Bezug aus ' + an.calibration + (an.calibration === 1 ? ' Film' : ' Filmen') + ' mit eigener Lautstärke; die Grundlautstärke wird dann nicht gebraucht.'
    : 'Sobald Filme eine eigene Lautstärke haben, richten sich die Vorschläge nach ihnen.';

  $('sBeqSection').hidden = !beqOn();
  if (beqOn()) {
    const au = state.beq.auto;
    $('sBeq').textContent = 'Katalog: ' + state.beq.status + (state.beq.loadedAt
      ? ', Stand ' + new Date(state.beq.loadedAt * 1000).toLocaleDateString('de-DE') : '') + '.'
      + (state.beq.names ? ' ' + state.beq.names[0].toUpperCase() + state.beq.names.slice(1) + '.' : '')
      + (au ? ' Automatisch zugeordnet: ' + au.matched + ' von ' + au.films + ' Filmen'
        + (au.checked < au.films || au.running ? ' (läuft noch, ' + au.checked + ' geprüft)' : '') + '.' : '');
    if (document.activeElement !== $('sBeqProfiles'))
      $('sBeqProfiles').value = Object.entries(s.beqProfiles || {}).map(([k, v]) => k + ' = ' + v).join('\n');
    if (document.activeElement !== $('sBasePreset')) presetOptions($('sBasePreset'), s.basePreset, 'Das zum BEQ-Profil passende');
    if (document.activeElement !== $('sBeqProfile')) $('sBeqProfile').value = s.beqProfile;
    const bq = state.storm.beq || { profiles: {} };
    const found = Object.entries(bq.profiles || {}).map(([name, p]) =>
      p.error ? p.error : '„' + name + '“ gehört zum Preset „' + p.preset + '“.');
    $('sBeqProfilesInfo').textContent = bq.error ? bq.error
      : found.length ? found.join(' ') + (s.beqPreset ? ' Ein Film mit BEQ startet gerade auf „' + s.beqPreset + '“.' : '')
      : 'Die BEQ-Profile werden gelesen, sobald die Storm an ist.';
  }
}
const saveSetting = (key, read) => act(async () => {
  try { await api('/api/settings', { [key]: read() }); }
  finally { await poll(); fillSettings(); }
});
$('sRemote').onchange = saveSetting('applyOnRemote', () => $('sRemote').checked);
$('sAutoVolume').onchange = saveSetting('autoVolume', () => $('sAutoVolume').checked);
$('sDialnorm').onchange = saveSetting('dialnorm', () => $('sDialnorm').checked);
const dBInput = id => () => Number($(id).value.trim().replace(',', '.').replace('−', '-') || 0);
$('sBaseVolume').onchange = saveSetting('baseVolume', dBInput('sBaseVolume'));
$('sVolumeOffset').onchange = saveSetting('volumeOffset', dBInput('sVolumeOffset'));
$('sMaxVolume').onchange = saveSetting('maxVolume', dBInput('sMaxVolume'));
$('sBeqProfiles').onchange = saveSetting('beqProfiles', () => $('sBeqProfiles').value);
$('sBasePreset').onchange = saveSetting('basePreset', () => $('sBasePreset').value);
$('sBeqProfile').onchange = saveSetting('beqProfile', () => $('sBeqProfile').value);
$('stormRefresh').onclick = act(async () => {
  $('stormRefresh').disabled = true;
  try { await api('/api/storm/refresh', {}); } finally { $('stormRefresh').disabled = false; await poll(); fillSettings(); }
});
$('beqRefresh').onclick = act(async () => {
  await api('/api/beq/refresh', {});
  toast('Der Katalog wird im Hintergrund aktualisiert.');
});
$('settingsOpen').onclick = () => { fillSettings(); $('settingsDialog').showModal(); };
$('settingsClose').onclick = () => $('settingsDialog').close();
$('folderSearch').onclick = act(async () => {
  $('folderSearch').disabled = true;
  $('sFolder').textContent = 'wird gesucht …';
  try {
    const { folder } = await api('/api/folder', {});
    if (folder) toast('Medienordner gefunden.');
  } finally { await poll(); fillSettings(); }
});

async function browseTo(entry) {
  const q = new URLSearchParams({ path: entry.path || '', via: entry.via || 'list', type: entry.type || 0 });
  const data = await api('/api/browse?' + q);
  browseStack.push(entry);
  $('browsePath').textContent = entry.path ? entry.name + ' · ' + entry.path : 'Laufwerke und Freigaben am Zidoo';
  $('browseUp').disabled = browseStack.length < 2;
  $('browsePick').disabled = !entry.path || entry.via !== 'list';
  const items = data.entries.map(e => el('li', {}, el('button', { type: 'button', onclick: act(() => browseTo(e)) }, e.name)));
  $('browseList').replaceChildren(...(items.length ? items
    : [el('li', {}, el('button', { type: 'button', disabled: '' }, 'Keine Unterordner.'))]));
}
async function openBrowse() {
  browseStack = [];
  await browseTo({ name: '', path: '', via: 'list', type: 0 });
  if (!$('browseDialog').open) $('browseDialog').showModal();
}
$('folderBrowse').onclick = act(openBrowse);
$('browseUp').onclick = act(async () => { browseStack.pop(); await browseTo(browseStack.pop()); });
$('browseCancel').onclick = () => $('browseDialog').close();
$('browsePick').onclick = act(async () => {
  await api('/api/folder', { path: browseStack[browseStack.length - 1].path });
  $('browseDialog').close();
  toast('Medienordner übernommen.');
  await poll(); fillSettings();
});

// ----------------------------------------------------------- Kopfleiste
$('editToggle').onclick = () => {
  editing = !editing;
  $('editToggle').setAttribute('aria-pressed', String(editing));
  $('editToggle').textContent = editing ? 'Fertig' : 'Bearbeiten';
  render(true);
};
$('search').addEventListener('input', () => { query = $('search').value; render(true); });
$('playAll').onclick = command(() => api('/api/playall', { folder: cur, category: filter || null }));
// Der gewünschte Zustand statt eines blinden Umschalters: Kino prüft frisch und sendet nur bei Bedarf.
$('barPause').onclick = command(() => api('/api/pause',
  { state: state && state.playing && state.playing.state === 'paused' ? 'playing' : 'paused' }));
$('barNext').onclick = command(() => api('/api/next', {}));
$('barStop').onclick = command(() => api('/api/stop', {}));

// ---------------------------------------------------------------- Takt
let pollNumber = 0, appliedPoll = 0;
async function poll() {
  const number = ++pollNumber;
  try {
    const next = await api('/api/state');
    const library = next.version !== version ? await api('/api/demos') : null;
    if (number < appliedPoll) return;
    appliedPoll = number;
    state = next;
    if (library) {
      demos = library; version = next.version;
      if (cur && !demos.some(d => inFolder(d, cur))) {
        let up = cur;
        while (up && !demos.some(d => inFolder(d, up))) up = up.includes('/') ? up.slice(0, up.lastIndexOf('/')) : '';
        openFolder(up);
      }
      if ($('settingsDialog').open) fillSettings();
    }
    if (noticeId !== null && state.notice.id !== noticeId && state.notice.text) toast(state.notice.text);
    noticeId = state.notice.id;
  } catch (e) {
    if (number < appliedPoll) return;
    appliedPoll = number;
    state = null;
  }
  render();
}
poll();
setInterval(poll, 1000);
