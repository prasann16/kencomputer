// Ken: one conversation, with tools and settings available when needed.
import { html, render, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo, useErrorBoundary } from '/vendor/preact-htm.js';

// ------------------------------------------------------------------ helpers

// Never a silent failure: if anything on the page breaks, say so, with a way out. Plain DOM,
// so it still works when the part that broke is the app itself.
function showFailure(message) {
  let bar = document.getElementById('page-error');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'page-error';
    bar.setAttribute('role', 'alert');
    document.body.append(bar);
  }
  const reload = Object.assign(document.createElement('button'), { textContent: 'Reload', onclick: () => location.reload() });
  console.error(message);
  remember(message);
  const report = openReport && Object.assign(document.createElement('button'), { textContent: 'Report it', onclick: () => openReport() });
  bar.replaceChildren(document.createTextNode('Something went wrong on this page. '), reload, ...(report ? [report] : []));
}
// The last few errors on this page go with a problem report, so a bug can be found without asking what happened.
const RECENT_ERRORS = [];
function remember(message) {
  RECENT_ERRORS.push(`${new Date().toISOString().slice(11, 19)} ${String(message).slice(0, 600)}`);
  if (RECENT_ERRORS.length > 5) RECENT_ERRORS.shift();
}
let openReport = null;  // set by App: opens Report a problem from anywhere
// "Script error." is a script from another site (a browser extension) failing: nothing of Ken's broke, and it can
// fire many times a second, so it's neither reported nor shown.
addEventListener('error', (e) => { if (!e.error && /^Script error\.?$/.test(e.message || '')) return; reportUiError(e.error || e.message, 'page'); showFailure(e.message); });
// A mouse click (on a button, tab or link) shouldn't leave a focus ring behind (it shows up on the next key press, like ⌘\).
// Keyboard presses (detail 0) keep focus, so tabbing still shows where you are.
addEventListener('click', (e) => { if (e.detail > 0) e.target.closest?.('button, a, [role="tab"]')?.blur(); });
addEventListener('unhandledrejection', (e) => reportUiError(e.reason, 'background'));

// A part of the page that breaks hides itself instead of taking the page down: chatting keeps working. The error goes to the console and, when crash reports are on, to Ken's crash reports.
const REPORTED = new Set();  // each error is sent once per page, and at most 10 of them: a loop never floods the site
function reportUiError(error, where) {
  console.error(`Ken page (${where}):`, error);
  try {
    const message = String(error?.stack || error?.message || error).slice(0, 4000);
    remember(message);
    if (REPORTED.has(message) || REPORTED.size >= 10) return;
    REPORTED.add(message);
    fetch('/api/ui-error', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ where, message }) }).catch(() => {});
  } catch {}
}
function Safe({ where, children }) {
  const [error] = useErrorBoundary((e) => reportUiError(e, where));
  return error ? null : children;
}

async function api(path, opts = {}) {
  const init = { method: opts.method || (opts.json !== undefined || opts.body !== undefined ? 'POST' : 'GET'), headers: {} };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers['Content-Type'] = 'application/json';
  } else if (opts.body !== undefined) {
    init.body = opts.body;
  }
  // Nothing waits forever: a request Ken doesn't answer fails with plain words, and whatever asked shows a way out.
  init.signal = AbortSignal.timeout(opts.timeout || 30000);
  let r;
  try { r = await fetch(path, init); }
  catch (e) {
    throw new Error(e.name === 'TimeoutError' || e.name === 'AbortError'
      ? 'Ken didn’t answer in time. Check your connection and try again.'
      : 'Can’t reach Ken right now. Check your connection and try again.');
  }
  if (r.status === 401) { location.reload(); throw new Error('signed out'); }
  // An answer that isn't Ken's data (the host's page while Ken's computer wakes or updates) is an error, never an
  // empty object the page then trusts; a list asked for (opts.list) must be a list. Whatever asked shows its way out.
  const data = r.status === 204 ? {} : await r.json().catch(() => undefined);  // 204: done, nothing to say
  if (r.ok && (data === undefined || (opts.list && !Array.isArray(data)))) throw Object.assign(new Error('Ken is waking up. Try again in a moment.'), { status: r.status });
  // A code from the host (e.g. "container_unreachable" while Ken's computer wakes) is never shown as is.
  const said = typeof data?.error === 'string' && !/^[a-z0-9_.-]+$/.test(data.error) ? data.error : '';
  if (!r.ok) throw Object.assign(new Error(said || (r.status >= 500 ? 'Ken is waking up. Try again in a moment.' : r.statusText)), { status: r.status });
  return data;
}

// Files the user attached; they show in their message, not as Ken's file cards.
const ATTACHED = new Set();
// Big files (a phone's raw video) go in 32 MB pieces: a proxy in front of a Ken in the cloud refuses any one request
// over 100 MB. A piece that doesn't get through (no connection, Ken waking or restarting) is tried again for up to
// 5 minutes, from what Ken already has, so a long upload isn't lost to a blip and nothing doubles. It used to give up
// after 6 seconds. Anything else (no room on Ken, signed out) is said at once.
const PIECE = 32 * 1024 * 1024;
const KEEP_TRYING_MS = 5 * 60000;
const notThrough = (e) => (e.status === undefined ? e.message !== 'signed out' : e.status >= 500 && e.status !== 507);
async function uploadPieces(pid, file, query, onProgress) {
  let offset = 0;
  // step(again): `again` is true when this isn't its first try. onProgress's second argument: it's waiting.
  const patient = async (step) => {
    for (let tries = 0, since = 0; ; tries++) {
      try {
        const r = await step(tries > 0);
        if (tries) onProgress?.(offset / file.size, false);
        return r;
      } catch (e) {
        since = since || Date.now();
        if (!notThrough(e) || Date.now() - since >= KEEP_TRYING_MS) throw new Error(`Couldn’t finish uploading ${file.name}. ${e.message}`);
        onProgress?.(offset / file.size, true);
        await new Promise((ok) => setTimeout(ok, Math.min(10000, 2000 * (tries + 1))));
      }
    }
  };
  const { id } = await patient(() => api(`/api/chats/${pid}/uploads`, { json: { name: file.name, size: file.size } }));
  // How much Ken has: a piece offered at the wrong place is answered with where to carry on, so an empty one asks.
  const has = () => api(`/api/chats/${pid}/uploads/${id}?offset=-1`, { method: 'PUT', body: '' });
  while (offset < file.size) {
    const from = offset;
    const r = await patient(async (again) => {
      if (again) {
        const now = await has();
        if (now.received !== from) return now;
      }
      return api(`/api/chats/${pid}/uploads/${id}?offset=${from}`, { method: 'PUT', body: file.slice(from, from + PIECE), timeout: 300000 });
    });
    offset = r.received;
    onProgress?.(offset / file.size, false);
  }
  return (await patient(() => api(`/api/chats/${pid}/uploads/${id}/done${query}`, { json: {}, timeout: 120000 }))).saved || [];
}

// fetch can't report how much it has sent, so a file upload goes through XMLHttpRequest to show a live percentage.
function sendWithProgress(path, body, onProgress) {
  return new Promise((ok, fail) => {
    const x = new XMLHttpRequest();
    x.open('POST', path);
    x.timeout = 600000;
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress?.(e.loaded / e.total); };
    x.onload = () => {
      if (x.status === 401) { location.reload(); return fail(new Error('signed out')); }
      let data = {};
      try { data = JSON.parse(x.responseText); } catch {}
      const said = typeof data.error === 'string' && !/^[a-z0-9_.-]+$/.test(data.error) ? data.error : '';
      if (x.status < 200 || x.status >= 300) return fail(new Error(said || (x.status >= 500 ? 'Ken is waking up. Try again in a moment.' : x.statusText)));
      ok(data);
    };
    x.onerror = () => fail(new Error('Can’t reach Ken right now. Check your connection and try again.'));
    x.ontimeout = () => fail(new Error('Ken didn’t answer in time. Check your connection and try again.'));
    x.send(body);
  });
}

async function upload(pid, list, attach, onProgress) {
  const query = attach ? '?attach=1' : '';
  let saved;
  if (typeof list[0] === 'string') saved = (await api(`/api/chats/${pid}/files/paths${query}`, { json: { paths: list }, timeout: 600000 })).saved || [];  // picked in the Mac app
  else {
    saved = [];
    const small = list.filter((f) => f.size <= 48 * 1024 * 1024), big = list.filter((f) => f.size > 48 * 1024 * 1024);
    // One percentage across every file picked together.
    const total = list.reduce((n, f) => n + f.size, 0) || 1;
    let done = 0;
    // Small files go up together, in batches under 90 MB: the proxy refuses any one request over 100 MB.
    const batches = [];
    for (const f of small) {
      const last = batches[batches.length - 1];
      if (last && last.size + f.size <= 90 * 1024 * 1024) { last.files.push(f); last.size += f.size; }
      else batches.push({ files: [f], size: f.size });
    }
    if (batches.length) onProgress?.(0);
    for (const b of batches) {
      const fd = new FormData();
      for (const f of b.files) fd.append('file', f, f.name);
      saved.push(...((await sendWithProgress(`/api/chats/${pid}/files${query}`, fd, (part) => onProgress?.((done + part * b.size) / total))).saved || []));
      done += b.size;
    }
    for (const f of big) {
      saved.push(...await uploadPieces(pid, f, query, (part, waiting) => onProgress?.((done + part * f.size) / total, waiting)));
      done += f.size;
    }
  }
  if (attach) saved.forEach((name) => ATTACHED.add(name));
  return saved;
}

const ago = (ts) => {
  const s = Date.now() / 1000 - ts;
  if (s < 60) return 'now';
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
};
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
const firstLine = (s) => String(s || '').trim().split('\n')[0];
const isImage = (name) => /\.(png|jpe?g|gif|webp|heic)$/i.test(name);
// Where the address points: #/home, #/ (Ken's chat), #/p/<agent>, #/projects and #/projects/<folder>, #/tasks,
// #/brain (and #/brain/<part>), #/chats (the agents), #/library.
const parseHash = () => {
  const h = location.hash, m = h.match(/^#\/p\/([a-z0-9-]+)(\/brain)?$/), pr = h.match(/^#\/projects(?:\/(.+))?$/), br = h.match(/^#\/brain(?:\/([a-z]+))?$/);
  let project = null; try { project = pr?.[1] ? decodeURIComponent(pr[1]) : null; } catch {}
  return { pid: m ? m[1] : null, brain: !!br || !!m?.[2], section: br?.[1] || null, list: h === '#/chats', home: h === '#/home', tasks: h === '#/tasks', projects: !!pr, project,
    library: /^#\/library(\/|$)/.test(h), libShow: h.match(/^#\/library\/([a-z]+)$/)?.[1] || 'all' };
};
const chatHref = (pid, brain = false) => (pid === 'home' ? '#/' : '#/p/' + pid) + (brain ? (pid === 'home' ? 'brain' : '/brain') : '');

// Keep the return path on this history entry so Forward and tab changes
// preserve it. Direct Settings links have no in-app entry to go back to.
function openSettings(section = '') {
  const from = location.hash || '#/';
  location.hash = '#/settings' + (section ? '/' + section : '');
  history.replaceState({ kenSettingsFrom: from }, '');
}

// A small menu that opens under its button and closes on a click anywhere else or Escape.
function usePopover() {
  const [open, setOpen] = useState(false), box = useRef(null);
  useLayoutEffect(() => {
    if (!open) return;
    const away = (e) => { if (!box.current?.contains(e.target)) setOpen(false); };
    const key = (e) => e.key === 'Escape' && setOpen(false);
    const moved = () => setOpen(false);
    addEventListener('pointerdown', away); addEventListener('keydown', key); addEventListener('hashchange', moved);
    return () => { removeEventListener('pointerdown', away); removeEventListener('keydown', key); removeEventListener('hashchange', moved); };
  }, [open]);
  return [open, setOpen, box];
}

// Hides or brings back the sidebar on a wide screen (a phone already shows one thing at a time). It sits at the left of
// the chat's top bar, not in the sidebar, so it is there either way and the sidebar can always be brought back.
// ⌘B (Ctrl+B off a Mac) does the same. The choice is kept on this computer.
const SIDE_KEY = /Mac|iPhone|iPad/.test(navigator.platform || '') ? '⌘B' : 'Ctrl+B';
const sideHiddenSaved = () => { try { return localStorage.getItem('ken-side-hidden') === '1'; } catch { return false; } };
function SideToggle({ hidden, onToggle }) {
  const label = hidden ? 'Show sidebar' : 'Hide sidebar';
  return html`<button class="icon-btn side-toggle" aria-label=${label} aria-pressed=${hidden ? 'true' : 'false'} title=${`${label} (${SIDE_KEY})`} onClick=${onToggle}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4.5" width="18" height="15" rx="3"/><path d="M9.5 4.5v15"/></svg></button>`;
}

// Their agents, as a list of chats: each is a chat of its own with one job. The list is a page reached from Brain
// (#/chats), so the first screen stays about their projects; everything an agent could do before, it still does.
function ChatList({ chats, seenAt, onNew, onAgentMenu }) {
  const list = chats.filter((c) => c.id !== 'home');
  // The chat whose ⋯ menu is open, and where the menu goes: at the row's right end. It is drawn here, as the page's own
  // child, not inside the row: in there the scrolling list cut it off (2026-12-14).
  const [menu, setMenu] = useState(null), side = useRef(null), menuBox = useRef(null);
  const dots = (id) => (e) => {
    if (menu?.id === id) return setMenu(null);
    const b = e.currentTarget.getBoundingClientRect();
    setMenu({ id, at: { left: Math.max(8, Math.min(b.right - 200, innerWidth - 208)), top: Math.max(8, Math.min(b.bottom + 4, innerHeight - 230)) } });
  };
  // It closes on a click anywhere else, Esc, another page opening, and when the page scrolls or the window changes
  // size (it is fixed to the window).
  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null), rows = side.current?.closest('.knows-page');
    const away = (e) => { if (!menuBox.current?.contains(e.target) && !e.target.closest?.('.row-more')) close(); };
    const key = (e) => e.key === 'Escape' && close();
    addEventListener('pointerdown', away); addEventListener('keydown', key); addEventListener('hashchange', close); addEventListener('resize', close); rows?.addEventListener('scroll', close);
    return () => { removeEventListener('pointerdown', away); removeEventListener('keydown', key); removeEventListener('hashchange', close); removeEventListener('resize', close); rows?.removeEventListener('scroll', close); };
  }, [menu]);
  const menuChat = menu && list.find((c) => c.id === menu.id);
  const item = (id, label, danger) => html`<${MenuRow} icon=${id} label=${label} danger=${danger} onClick=${() => { setMenu(null); onAgentMenu(id, menuChat.id); }}/>`;
  return html`<div class="knows-page"><div class="knows-inner agents-page" ref=${side}>
    <a class="text-action brain-back" href="#/brain">‹ Brain</a>
    <div class="brain-heading"><h1>Agents</h1><button class="btn sm" onClick=${onNew}>New agent</button></div>
    <p class="brain-intro">An agent is a separate chat with one job of its own, like answering your customers. For your own work, a project is enough.</p>
    ${list.length ? html`<nav class="chat-rows">${list.map((c) => html`<div class="chat-row-wrap"><a class="chat-row" href=${chatHref(c.id)}>
      <i class=${'chat-ava' + (c.emoji ? ' emoji' : '')} aria-hidden="true">${c.emoji || (c.name || '?').trim().charAt(0).toUpperCase()}</i>
      <span class="chat-row-text"><span class="chat-row-top"><b>${c.name}</b><small>${c.busy ? 'working…' : c.last_ts ? ago(c.last_ts) : ''}</small></span>
      <span class="chat-row-last">${c.last ? firstLine(c.last) : ' '}</span></span>
      ${c.last_ts > (seenAt[c.id] || 0) && html`<i class="chat-unread" aria-label="Unread"></i>`}</a>
      ${onAgentMenu && html`<${RowDots} name=${c.name} open=${menu?.id === c.id} onToggle=${dots(c.id)}/>`}</div>`)}</nav>` : html`<p class="np-note">No agents yet.</p>`}
    ${menuChat && html`<div class="pop-menu side-menu" role="menu" style=${menu.at} ref=${menuBox}>${item('edit', 'Brain')}${item('rename', 'Rename…')}${item('clear', 'Clear…')}${window.kenDesktop?.openFolder && item('open', 'Open in Finder')}${item('delete', 'Delete…', true)}</div>`}
  </div></div>`;
}

// Their Library: the photos and videos they've put in for Ken to use (in cloud storage, never on Ken's computer).
// Grouped by trip or month; tap one to see it, select some to download or remove.
const gbLabel = (b) => b >= 1e9 ? `${(b / 1e9).toFixed(b >= 1e10 ? 0 : 1)} GB` : `${Math.max(1, Math.round(b / 1e6))} MB`;
const runtime = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}`;
// Their Library lives with the site (R2), not on Ken's computer: browsing it never wakes Ken.
const LIB = '/account/library/';
async function lib(path, opts = {}) {
  const r = await fetch(LIB + path, { credentials: 'same-origin', ...opts, headers: { ...(opts.json ? { 'content-type': 'application/json' } : {}), ...(opts.headers || {}) }, body: opts.json ? JSON.stringify(opts.json) : opts.body });
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(out.error || 'Something went wrong. Try again.'), { status: r.status });
  return out;
}
// One file up, in pieces (each under the site's request limit); onPart gets the bytes sent so far.
async function uploadToLibrary(file, onPart, extra = {}) {
  const s = await lib('start', { method: 'POST', json: { name: file.name, size: file.size, type: file.type, source: 'web', taken_at: file.lastModified || undefined, ...extra } });
  const parts = [];
  for (let n = 1, at = 0; at < file.size || n === 1; n++, at += s.part) {
    parts.push(await lib(`part?id=${s.id}&upload=${encodeURIComponent(s.upload)}&n=${n}`, { method: 'PUT', body: file.slice(at, at + s.part) }));
    onPart(Math.min(file.size, at + s.part));
    if (at + s.part >= file.size) break;
  }
  return lib('done', { method: 'POST', json: { id: s.id, upload: s.upload, parts } });
}
// What's going up to their Library, for every screen: picked files show at once (this browser's own copy) with a ring
// that fills as they go, one after another; leaving the Library doesn't stop them.
const libraryPicture = new Map(); // id → this browser's copy, until Ken's computer has made the thumbnail
const libraryQueue = { items: [], running: false, watchers: new Set(), arrived: new Set() };
const libTell = () => libraryQueue.watchers.forEach((w) => w());
function addToLibraryQueue(files) {
  const fresh = [...files].map((file, i) => ({ key: Date.now() + '-' + i + '-' + Math.random().toString(36).slice(2, 6), file, url: /^(image|video)\//.test(file.type) ? URL.createObjectURL(file) : '', kind: file.type.startsWith('video/') ? 'video' : file.type.startsWith('image/') ? 'photo' : 'file', progress: 0 }));
  libraryQueue.items = [...fresh, ...libraryQueue.items]; libTell();
  runLibraryQueue();
}
async function runLibraryQueue() {
  if (libraryQueue.running) return;
  libraryQueue.running = true;
  try {
    for (let next; (next = libraryQueue.items.find((p) => !p.failed && !p.started));) {
      next.started = true;
      const key = next.key, file = next.file, url = next.url;
      const set = (change) => { libraryQueue.items = libraryQueue.items.map((p) => p.key === key ? { ...p, ...change } : p); libTell(); };
      try {
        const r = await uploadToLibrary(file, (sent) => set({ progress: Math.min(0.99, sent / Math.max(1, file.size)) }));
        if (url) libraryPicture.set(r.id, url);
        libraryQueue.items = libraryQueue.items.filter((p) => p.key !== key); libTell();
        libraryQueue.arrived.forEach((f) => f());
      } catch (e) { set({ failed: e.message || "Couldn't add this one.", started: false }); }
    }
  } finally { libraryQueue.running = false; }
}
function useLibraryQueue() {
  const [, bump] = useState(0);
  useEffect(() => { const w = () => bump((n) => n + 1); libraryQueue.watchers.add(w); return () => libraryQueue.watchers.delete(w); }, []);
  return libraryQueue.items;
}
// Their Library by id, for showing a message's photos (kept fresh wherever the list is loaded).
const libraryIndex = new Map();
const libraryWatch = new Set();
let libraryAt = 0;
function indexLibrary(r) {
  libraryAt = Date.now();
  for (const g of r?.groups || []) for (const it of g.items) libraryIndex.set(it.id, it);
  libraryWatch.forEach((w) => w());
}
// The site's photo links last a day: a chat left open longer asks for fresh ones when a picture won't load,
// or when the tab comes back after hours away.
let libraryFetching = false;
function refreshLibrary() {
  if (libraryFetching || Date.now() - libraryAt < 60000) return;
  libraryFetching = true;
  fetch(LIB + 'list', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : null).then((l) => l && indexLibrary(l)).catch(() => {}).finally(() => { libraryFetching = false; });
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && libraryAt && Date.now() - libraryAt > 6 * 3600000) refreshLibrary(); });
function useLibraryIndex() {
  const [, bump] = useState(0);
  useEffect(() => { const w = () => bump((n) => n + 1); libraryWatch.add(w); return () => libraryWatch.delete(w); }, []);
  return libraryIndex;
}
// "Use with Ken" in the Library: these wait in Ken's message box until sent.
const libraryToAttach = { items: [], watchers: new Set() };
function attachFromLibrary(items) { libraryToAttach.items = items; libraryToAttach.watchers.forEach((w) => w()); }
const libItem = (it) => ({ id: it.id, kind: it.kind, name: it.name, place: it.place || '' });

// The photos on a message (theirs, or ones Ken picked): the pictures themselves, one big or a row; click to look.
function LibraryPhotos({ items }) {
  const index = useLibraryIndex();
  const [open, setOpen] = useState(null);
  const known = items.map((it) => index.get(it.id)).filter(Boolean);
  if (!items.length) return null;
  const shown = items.slice(0, 4);
  return html`<div class=${'msg-photos n' + shown.length}>${shown.map((it, i) => {
    const full = index.get(it.id), pic = full ? (full.thumb || libraryPicture.get(full.id)) : null;
    return html`<button class="msg-photo" aria-label=${(it.kind === 'video' ? 'Video' : 'Photo') + (it.place ? ', ' + it.place : '')} onClick=${() => full && setOpen(known.indexOf(full))}>
      ${pic ? html`<img src=${pic} alt="" loading="lazy" onError=${refreshLibrary}/>` : it.kind === 'file' ? html`<span class="lib-file">${Glyph('file')}<small>${it.name}</small></span>` : ''}
      ${it.kind === 'video' && full?.duration > 0 && html`<span class="lib-dur">${runtime(full.duration)}</span>`}
      ${i === 3 && items.length > 4 && html`<span class="msg-more">+${items.length - 4}</span>`}</button>`;
  })}${open !== null && html`<${LibraryViewer} items=${known} at=${open} onAt=${setOpen} onClose=${() => setOpen(null)} onDownload=${(it) => { location.href = it.url + '?download'; }}/>`}</div>`;
}

// "From your Library" in a chat's +: pick photos, they go with the message.
function LibraryPicker({ onPick, onClose }) {
  const [list, setList] = useState(() => cached('library'));
  const [picked, setPicked] = useState([]);
  useEffect(() => { lib('list').then((r) => { setList(r); keep('library', r); indexLibrary(r); }).catch(() => {}); }, []);
  useEffect(() => { const key = (e) => e.key === 'Escape' && onClose(); addEventListener('keydown', key); return () => removeEventListener('keydown', key); }, []);
  const all = (list?.groups || []).flatMap((g) => g.items).filter((it) => it.kind !== 'file');
  const toggle = (it) => setPicked((p) => p.some((x) => x.id === it.id) ? p.filter((x) => x.id !== it.id) : [...p, it]);
  return html`<div class="scrim center" onClick=${onClose}><div class="lib-picker" role="dialog" aria-label="From your Library" onClick=${(e) => e.stopPropagation()}>
    <header><b>From your Library</b><button class="icon-btn" aria-label="Close" onClick=${onClose}>${Icon.close}</button></header>
    ${!list ? html`<p class="lib-note">Loading…</p>` : !all.length ? html`<p class="lib-note">No photos or videos yet. <a href="#/library" onClick=${onClose}>Add photos</a></p>`
      : html`<div class="lib-grid">${all.map((it) => { const on = picked.some((x) => x.id === it.id); return html`<button class=${'lib-tile' + (on ? ' picked' : '')} aria-pressed=${on} aria-label=${(it.kind === 'video' ? 'Video' : 'Photo') + ', ' + it.when} onClick=${() => toggle(it)}>
          ${(it.thumb || libraryPicture.get(it.id)) && html`<img src=${it.thumb || libraryPicture.get(it.id)} alt="" loading="lazy"/>`}
          ${it.kind === 'video' && it.duration > 0 && html`<span class="lib-dur">${runtime(it.duration)}</span>`}
          <span class="lib-check" style="opacity:1">${on ? Icon.check : ''}</span></button>`; })}</div>`}
    <footer><button class="btn primary" disabled=${!picked.length} onClick=${() => onPick(picked)}>${picked.length ? `Add ${picked.length}` : 'Pick some'}</button></footer>
  </div></div>`;
}

const LIB_TABS = [['all', 'All'], ['photo', 'Photos'], ['video', 'Videos'], ['ken', 'By Ken'], ['file', 'Files']];
const libFits = { all: () => true, photo: (it) => it.kind === 'photo', video: (it) => it.kind === 'video', ken: (it) => it.source === 'ken', file: (it) => it.kind === 'file' };
const ring = (p) => html`<svg class="lib-ring" viewBox="0 0 30 30" aria-hidden="true"><circle cx="15" cy="15" r="12"/><circle cx="15" cy="15" r="12" style=${{ strokeDasharray: 75.4, strokeDashoffset: 75.4 * (1 - Math.max(0.04, p)) }}/></svg>`;
const BACK = html`<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>`;

// From Google Photos (the site does the Google part). The window is opened in the click itself (or the browser blocks
// it) at google/start?n=<run>; this waits while they pick there, then has the site copy each one in. `run` names this
// click, so a window or run left from an earlier click never answers for it. Gives back what to tell them.
const GOOGLE_PHOTOS_OFF = "Google Photos isn't set up for Ken yet. You can add photos from this computer for now.";
function openGooglePhotos(run) {
  return window.open(LIB + 'google/start?n=' + run, 'ken-google-photos', 'popup,width=1000,height=760');
}
async function fromGooglePhotos(run, stopped, onProgress) {
  try {
    let items = null;
    for (const until = Date.now() + 30 * 60_000; !items;) {
      if (stopped()) return '';
      if (Date.now() > until) throw new Error('Google Photos took too long. Please try again.');
      const s = await lib('google/status?n=' + run);
      if (s.state === 'picked') items = (await lib('google/items', { method: 'POST' })).items;
      else await new Promise((r) => setTimeout(r, (s.poll || 2) * 1000));
    }
    if (!items.length) return 'Nothing was picked in Google Photos.';
    let added = 0, missed = '';
    for (const [i, it] of items.entries()) {
      if (stopped()) break;
      onProgress(i, items.length);
      try { await lib('google/take', { method: 'POST', json: { id: it.id } }); added++; }
      catch (e) { if (e.status === 413) throw e; missed = e.message; }
    }
    return missed ? `${added} of ${items.length} added. ${missed}` : added === 1 ? 'Added to your Library.' : `${added} added to your Library.`;
  } finally { lib('google/done?n=' + run, { method: 'POST' }).catch(() => {}); }
}
// The sidebar on the Library tab: what to show (All, Photos, Videos…) and a jump to each trip or month.
function LibraryNav({ lib, show }) {
  const all = lib?.groups ? lib.groups.flatMap((g) => g.items) : [];
  const kinds = LIB_TABS.filter(([id]) => id === 'all' || all.some(libFits[id]));
  const groups = (lib?.groups || []).map((g, i) => ({ ...g, i, n: g.items.filter(libFits[show] || libFits.all).length })).filter((g) => g.n);
  const jump = (i) => document.getElementById('lib-g-' + i)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  return html`<nav class="chat-rows lib-nav">
    ${kinds.map(([id, label]) => html`<a class=${'lib-nav-row' + (show === id ? ' sel' : '')} href=${id === 'all' ? '#/library' : '#/library/' + id}><span>${label}</span><small>${all.filter(libFits[id]).length || ''}</small></a>`)}
    ${groups.length > 1 && html`<h3 class="lib-nav-head">Trips and months</h3>${groups.map((g) => { const [place, when] = g.title.includes(' · ') ? g.title.split(' · ') : [g.title, '']; return html`<button class="lib-nav-row" onClick=${() => jump(g.i)}><span>${place}${when && html`<em>${when}</em>`}</span><small>${g.n}</small></button>`; })}`}
  </nav>`;
}
function LibraryPage({ toast, show = 'all', onChanged }) {
  const [lib_, setLib] = useState(() => cached('library'));
  const [picked, setPicked] = useState(new Set());
  const [open, setOpen] = useState(null); // index into what's shown
  const [selecting, setSelecting] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [over, setOver] = useState(false);
  const chooser = useRef(null);
  const pending = useLibraryQueue();
  const [adding, setAdding, addBox] = usePopover(); // the Add menu (only when Google Photos is on for them)
  const [google, setGoogle] = useState(null); // while they pick in Google Photos: { done, total } once copying
  const googleRun = useRef(null);
  const load = () => lib('list').then((r) => { setLib(r); keep('library', r); indexLibrary(r); onChanged?.(r); }).catch((e) => e.status === 404 ? setLib({ off: true }) : toast(e.message));
  useEffect(() => { load(); libraryQueue.arrived.add(load); return () => libraryQueue.arrived.delete(load); }, []);
  useEffect(() => {
    if (!lib_?.groups?.some((g) => g.items.some((it) => !it.thumb && it.kind !== 'file'))) return;
    const t = setTimeout(load, 8000); return () => clearTimeout(t);
  }, [lib_]);
  const all = lib_?.groups ? lib_.groups.flatMap((g) => g.items) : [];
  const tabs = LIB_TABS.filter(([id]) => id === 'all' || all.some(libFits[id]));
  const showing = tabs.some(([id]) => id === show) ? show : 'all';
  const groups = (lib_?.groups || []).map((g, i) => ({ ...g, i, items: g.items.filter(libFits[showing]) })).filter((g) => g.items.length);
  const shown = groups.flatMap((g) => g.items);
  const choosing = selecting || picked.size > 0;
  useEffect(() => { setConfirming(false); }, [picked]);
  const toggle = (id) => setPicked((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const chosen = all.filter((it) => picked.has(it.id));
  const download = (items) => items.forEach((it, i) => setTimeout(() => { const a = document.createElement('a'); a.href = it.url + '?download'; a.download = it.name; document.body.appendChild(a); a.click(); a.remove(); }, i * 400));
  const remove = async (ids) => {
    try { await lib('remove', { method: 'POST', json: { ids } }); } catch (e) { toast(e.message); }
    setPicked(new Set()); setConfirming(false); setSelecting(false); setOpen(null); load();
  };
  const add = (files) => files?.length && addToLibraryQueue(files);
  const fromGoogle = async () => {
    setAdding(false);
    if (!lib_?.google) return toast(GOOGLE_PHOTOS_OFF);
    const run = Math.random().toString(36).slice(2, 10);
    if (!openGooglePhotos(run)) return toast('Your browser blocked the Google Photos window. Allow pop-ups for this page, then try again.');
    const current = () => googleRun.current === run;
    googleRun.current = run; setGoogle({});
    try { const said = await fromGooglePhotos(run, () => !current(), (i, n) => current() && setGoogle({ done: i, total: n })); if (said && current()) toast(said); }
    catch (e) { if (current()) toast(e.message); }
    finally { if (current()) { googleRun.current = null; setGoogle(null); } load(); }
  };
  // Add: straight to the file chooser, or a small menu when Google Photos is on for them.
  const addClick = () => (lib_?.google ? setAdding(!adding) : chooser.current.click());
  const addMenu = adding && html`<div class="pop-menu lib-add-menu" role="menu">
    <button role="menuitem" class="pop-row" onClick=${() => { setAdding(false); chooser.current.click(); }}>From this computer</button>
    <button role="menuitem" class="pop-row" onClick=${fromGoogle}>From Google Photos</button></div>`;
  const pic = (it) => it.thumb || libraryPicture.get(it.id);
  const empty = lib_ && !lib_.off && !all.length && !pending.length;
  if (lib_?.off) return html`<div class="library"><header class="lib-head"><a class="lib-back narrow-only" href="#/home" aria-label="Back">${BACK}</a><h1>Library</h1></header><p class="lib-note">Your Library isn't on yet.</p></div>`;
  const item = open !== null ? shown[open] : null;
  const retry = (key) => { libraryQueue.items = libraryQueue.items.map((x) => x.key === key ? { ...x, failed: '', started: false } : x); libTell(); runLibraryQueue(); };
  return html`<div class=${'library' + (choosing ? ' selecting' : '') + (over ? ' over' : '')} onDragOver=${(e) => { e.preventDefault(); setOver(true); }} onDragLeave=${(e) => e.currentTarget === e.target && setOver(false)} onDrop=${(e) => { e.preventDefault(); setOver(false); add(e.dataTransfer.files); }}>
    <input ref=${chooser} type="file" multiple hidden onChange=${(e) => { add(e.target.files); e.target.value = ''; }}/>
    <header class="lib-head">
      <a class="lib-back narrow-only" href="#/home" aria-label="Back">${BACK}</a>
      <h1>Library</h1>
      ${all.length > 0 && html`<button class="lib-text-btn" onClick=${() => { setSelecting(!choosing); setPicked(new Set()); }}>${choosing ? 'Done' : 'Select'}</button>`}
      ${!empty && html`<span class="pop" ref=${addBox}><button class="lib-add" aria-expanded=${lib_?.google ? adding : undefined} aria-label="Add photos and videos" title="Add photos and videos" disabled=${!!google} onClick=${addClick}>${Glyph('plus')}<span>Add</span></button>${addMenu}</span>`}
    </header>
    ${google && html`<div class="lib-google" role="status">${google.total ? `Adding ${google.done + 1} of ${google.total} from Google Photos…` : 'Pick photos and videos in the Google Photos window.'} <button class="lib-text-btn" onClick=${() => { googleRun.current = null; setGoogle(null); }}>Cancel</button></div>`}
    ${empty ? html`<div class="lib-empty">
      <span class="lib-ghosts"><i></i><i></i><i></i></span>
      <b>Nothing here yet</b><span>Add photos and videos for Ken to use.</span>
      <button class="btn primary" onClick=${() => chooser.current.click()}>${Glyph('plus')} Add photos</button>
      ${lib_?.google && html`<button class="btn sm ghost" disabled=${!!google} onClick=${fromGoogle}>From Google Photos</button>`}
    </div>` : html`
      ${tabs.length > 2 && html`<nav class="lib-tabs" role="tablist">${tabs.map(([id, label]) => html`<a role="tab" aria-selected=${showing === id} href=${id === 'all' ? '#/library' : '#/library/' + id}>${label}</a>`)}</nav>`}
      ${pending.length > 0 && showing === 'all' && html`<div class="lib-grid lib-adding">${pending.map((p) => html`<button class="lib-tile" aria-label=${p.failed ? "Couldn't add. Click to try again." : `Adding, ${Math.round(p.progress * 100)}%`} title=${p.failed || ''} onClick=${() => p.failed && retry(p.key)}>
        ${p.url ? (p.kind === 'video' ? html`<video src=${p.url} muted playsinline preload="metadata"></video>` : html`<img src=${p.url} alt=""/>`) : html`<span class="lib-file">${Glyph('file')}<small>${p.file.name}</small></span>`}
        <span class="lib-veil">${p.failed ? html`<span class="lib-retry">↻</span>` : ring(p.progress)}</span></button>`)}</div>`}
      ${groups.map((g) => { const [place, when] = g.title.includes(' · ') ? g.title.split(' · ') : [g.title, '']; return html`<section class="lib-group" id=${'lib-g-' + g.i}>
        <h2><span>${place}</span><small>${[when, g.items.length].filter(Boolean).join(' · ')}</small></h2>
        <div class="lib-grid">${g.items.map((it) => html`<button class=${'lib-tile' + (picked.has(it.id) ? ' picked' : '')} aria-label=${it.kind === 'file' ? it.name : `${it.kind === 'video' ? 'Video' : 'Photo'}, ${it.when}`}
            onClick=${() => (choosing ? toggle(it.id) : it.kind === 'file' ? download([it]) : setOpen(shown.indexOf(it)))}>
          ${pic(it) ? html`<img src=${pic(it)} alt="" loading="lazy"/>` : it.kind === 'file' ? html`<span class="lib-file">${Glyph('file')}<small>${it.name}</small></span>` : ''}
          ${it.kind === 'video' && it.duration > 0 && html`<span class="lib-dur">${runtime(it.duration)}</span>`}
          ${it.source === 'ken' && html`<span class="lib-ken" title="Made by Ken">✦</span>`}
          <span class="lib-check" role="checkbox" aria-checked=${picked.has(it.id)} onClick=${(e) => { e.stopPropagation(); toggle(it.id); }}>${picked.has(it.id) ? Icon.check : ''}</span>
        </button>`)}</div></section>`; })}`}
    ${picked.size > 0 && html`<div class="lib-bar" role="toolbar">${confirming
      ? html`<span>Delete ${picked.size === 1 ? 'this' : `these ${picked.size}`} for good? It can’t be undone.</span><button onClick=${() => setConfirming(false)}>Cancel</button><button class="strong" onClick=${() => remove([...picked])}>Delete</button>`
      : html`<span>${picked.size} selected</span><button onClick=${() => download(chosen)}>Download</button><button onClick=${() => setConfirming(true)}>Delete</button><button class="strong ink" onClick=${() => { attachFromLibrary(chosen.map(libItem)); location.hash = '#/'; }}>Use with Ken</button>`}</div>`}
    ${over && html`<div class="lib-drop" aria-hidden="true"><span>Drop to add</span></div>`}
    ${item && html`<${LibraryViewer} items=${shown} at=${open} onAt=${setOpen} onClose=${() => setOpen(null)} onDownload=${(it) => download([it])} onRemove=${(it) => remove([it.id])}/>`}
  </div>`;
}

// One photo or video, the whole window: arrows (or ← →) for the next, Esc to close. Where and when under it.
function LibraryViewer({ items, at, onAt, onClose, onDownload, onRemove }) {
  const it = items[at];
  const [asking, setAsking] = useState(false);
  useEffect(() => {
    const key = (e) => { if (e.key === 'Escape') onClose(); if (e.key === 'ArrowRight' && at < items.length - 1) onAt(at + 1); if (e.key === 'ArrowLeft' && at > 0) onAt(at - 1); };
    addEventListener('keydown', key); return () => removeEventListener('keydown', key);
  }, [at, items.length]);
  useEffect(() => setAsking(false), [at]);
  if (!it) return null;
  const src = it.kind === 'photo' && /\.(heic|heif|dng)$/i.test(it.name) ? (it.thumb || it.url) : it.url;
  return html`<div class="lib-viewer" role="dialog" aria-label=${it.place || 'Photo'} onClick=${onClose}>
    <button class="lib-v-close" aria-label="Close" onClick=${onClose}>${Icon.close}</button>
    ${at > 0 && html`<button class="lib-v-nav prev" aria-label="Previous" onClick=${(e) => { e.stopPropagation(); onAt(at - 1); }}>${BACK}</button>`}
    ${at < items.length - 1 && html`<button class="lib-v-nav next" aria-label="Next" onClick=${(e) => { e.stopPropagation(); onAt(at + 1); }}>${BACK}</button>`}
    <div class="lib-v-media">${it.kind === 'video' ? html`<video key=${it.id} src=${it.url} poster=${it.thumb || undefined} controls playsinline autoplay onClick=${(e) => e.stopPropagation()}></video>` : html`<img key=${it.id} src=${src} alt="" onClick=${(e) => e.stopPropagation()}/>`}</div>
    <div class="lib-v-foot" onClick=${(e) => e.stopPropagation()}>
      <span class="lib-v-cap"><b>${it.place || (it.kind === 'video' ? 'Video' : 'Photo')}</b><small>${it.when}</small></span>
      ${asking ? html`<span class="lib-v-acts"><button onClick=${() => setAsking(false)}>Cancel</button><span>Delete for good?</span><button class="strong" onClick=${() => onRemove(it)}>Delete</button></span>`
        : html`<span class="lib-v-acts"><button onClick=${() => onDownload(it)}>${Glyph('download')} Download</button>${onRemove && html`<button onClick=${() => setAsking(true)}>${Glyph('trash')} Delete</button>`}<button class="strong ink" onClick=${() => { attachFromLibrary([libItem(it)]); onClose(); location.hash = '#/'; }}>Use with Ken</button></span>`}
    </div>
  </div>`;
}

// ⋯ on a chat in the sidebar (on hover, wide screens): Brain, Rename, Clear, Delete. Its menu opens to the right of
// the sidebar, like a messaging app's; the sidebar draws it (ChatList). Ken itself can't be renamed or deleted, so it
// only has Brain and Clear.
const MENU_ICONS = {
  edit: 'M4 7h10M18 7h2M4 17h2M10 17h10M14 5v4M8 15v4',
  rename: 'M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5Z',
  clear: 'M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5',
  delete: 'M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v5M14 11v5',
  chat: 'M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-2 2V11.5a9.5 9.5 0 0 1 19 0Z',
  open: 'M3 7V5h7l2 3h9v12H3V7Z',
  settings: 'm9 3-1 3-3 1-2 5 2 5 3 1 1 3h6l1-3 3-1 2-5-2-5-3-1-1-3H9ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
};
// One row of either menu: an icon and a label; `as` is 'a' for a link (Brain, Chat).
const MenuRow = ({ icon, label, onClick, danger, href, disabled }) => {
  const svg = html`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${MENU_ICONS[icon]}/></svg>${label}`;
  const cls = 'pop-row' + (danger ? ' danger' : '');
  return href ? html`<a role="menuitem" class=${cls} href=${href} onClick=${onClick}>${svg}</a>` : html`<button role="menuitem" class=${cls} disabled=${disabled} onClick=${onClick}>${svg}</button>`;
};
const RowDots = ({ name, open, onToggle }) => html`<div class=${'pop row-more' + (open ? ' open' : '')}><button class="proj-more" aria-label=${`${name} options`} title="Options" aria-haspopup="menu" aria-expanded=${open} onClick=${onToggle}><svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg></button></div>`;

// ⋯ at the top of a chat on a phone: everything the wide bar and the sidebar's ⋯ offer, so nothing is hidden on a small
// screen: its model, Brain, Rename, Clear, Settings and Delete.
function ChatMenu({ pid, brain, model, catalog, onRuntime, changingBrain, connected, onClear, clearing, onPick, onSettings }) {
  const [open, setOpen, box] = usePopover();
  const pick = (id) => { setOpen(false); onPick(id); };
  return html`<div class="pop narrow-only" ref=${box}><button class="proj-more" aria-label="Chat options" title="Chat options" aria-haspopup="menu" aria-expanded=${open} onClick=${() => setOpen(!open)}><svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg></button>
    ${open && html`<div class="pop-menu" role="menu">
      ${model && !model.credits && !model.ais?.length && html`<div class="pop-model narrow-only"><${ModelPicker} model=${model} catalog=${catalog} disabled=${changingBrain} onChange=${onRuntime}/></div>`}
      <${MenuRow} icon=${brain ? 'chat' : 'edit'} label=${brain ? 'Chat' : 'Brain'} href=${chatHref(pid, !brain)} onClick=${() => setOpen(false)}/>
      ${onPick && html`<${MenuRow} icon="rename" label="Rename…" onClick=${() => pick('rename')}/>`}
      ${connected && !brain && html`<${MenuRow} icon="clear" label="Clear…" disabled=${clearing} onClick=${() => { setOpen(false); onClear(); }}/>`}
      ${onPick && window.kenDesktop?.openFolder && html`<${MenuRow} icon="open" label="Open in Finder" onClick=${() => pick('open')}/>`}
      <${MenuRow} icon="settings" label="Settings" onClick=${() => { setOpen(false); onSettings(); }}/>
      ${onPick && html`<${MenuRow} icon="delete" label="Delete…" danger onClick=${() => pick('delete')}/>`}
    </div>`}</div>`;
}

// Just enough markdown for chat: code blocks, tables, `code`, **bold**, links, • bullets. Never raw HTML.
const URL_RE = /(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"`*])/g;
// Files Ken names open on click: [name](/path), `work/report.md`, or a full path in the text.
const LINK_RE = /\[([^\]\n]+)\]\(<?([^()\s<>]+|[^()<>\n]+(?=>))>?\)/g;
const PATH_RE = /((?:~|\/)[^\s<>()`'"*]*\/[^\s<>()`'"*]*\.[A-Za-z0-9]{1,5})(?![\w/])/g;
const isPath = (s) => (/^(~\/|\/|[\w.-]+\/)\S*(\.[A-Za-z0-9]{1,5}|\/)$/.test(s) || /^~?\/[^\n`]*\/[^\n`/]*\S\.[A-Za-z0-9]{1,20}$/.test(s)) && !/^\/\//.test(s);
let notify = () => {}, showDoc = () => {};
// Ken on a computer in the cloud, used in the browser (from /api/meta): no Mac features, and its own browser if the plan has one.
let HOSTED = false, HOSTED_BROWSER = false;
// Ken in the cloud: its computer sleeps after 5 quiet minutes, and awake time counts against the plan. A tab nobody
// has touched for this long (no typing, clicking, scrolling) stops talking to it, even while it's on screen.
const IDLE_MS = 5 * 60000;
let lastTouch = Date.now(), napping = false;
const idleTab = () => HOSTED && (document.hidden || napping);
const sharedUrl = (path) => `/api/file?path=${encodeURIComponent(path)}`;
// A video's picture, shown in its place until it plays (web.py poster): never a black box. `query` as for watchUrl.
const posterUrl = (query) => `/api/poster?${query}`;
// Ken in the cloud with their Library on: a video in the chat plays from the copy the site keeps (ken-hosted
// previews.ts), so it starts at once without waking Ken's computer; with none kept, the site sends the player to the
// same URL as before. Saving still gets the original from Ken.
let STORED_VIDEO = false;
const watchUrl = (query, before) => STORED_VIDEO ? `/account/previews?${query}` : before;
async function openFile(path) {
  try {
    const found = await api('/api/open', { json: { path } });
    if (/\.(md|markdown)$/i.test(found.path)) {  // a write-up reads best right here, formatted
      const r = await fetch(sharedUrl(found.path));
      if (r.ok) return showDoc({ ...found, text: await r.text() });
    }
    if (window.kenDesktop?.openFile) await window.kenDesktop.openFile(found.path);
    else if (!found.folder) {  // downloaded: opened on its own a file is served sandboxed, where the browser's player can't run
      const a = document.createElement('a');
      a.href = sharedUrl(found.path) + '&download'; a.download = found.path.split('/').pop();
      document.body.appendChild(a); a.click(); a.remove();
    }
    else notify('That’s a folder on the computer Ken runs on: ' + found.path);
  } catch (e) { notify(e.message); }
}
const fileLink = (path, label) => html`<a class="file-link" href="#" title=${path} onClick=${(e) => { e.preventDefault(); openFile(path); }}>${label}</a>`;
function words(text) {
  return text.split(URL_RE).map((part, j) => {
    if (j % 2) return link(part, part);
    return part.split(PATH_RE).map((p, k) => k % 2 ? fileLink(p, p.split('/').pop())
      : p.split(/\*\*([^*\n]+)\*\*/g).map((b, n) => (n % 2 ? html`<b>${b}</b>`
        : b.split(/(?<![*\w])\*([^*\s][^*\n]*?)\*(?![*\w])/g).map((t, q) => (q % 2 ? html`<i>${t}</i>` : t)))));
  });
}
// A connect link from Ken (…/account/apps/connect/<app>) is a Connect button here: it starts the connection with this
// app's own sign-in, so it never lands on a sign-in page in the browser (where signing in another way made a second
// account that got the app: 2026-12-02), and it comes back to this chat.
const CONNECT_RE = /^https?:\/\/[^/]+\/account\/apps\/connect\/([a-z0-9_-]{1,60})(?:[?#].*)?$/;
const APP_NAMES = { gmail: 'Gmail', googlecalendar: 'Google Calendar', googledrive: 'Google Drive', googlesheets: 'Google Sheets', googledocs: 'Google Docs',
  notion: 'Notion', slack: 'Slack', github: 'GitHub', linkedin: 'LinkedIn', twitter: 'X', instagram: 'Instagram', youtube: 'YouTube', outlook: 'Outlook', hubspot: 'HubSpot' };
const appName = (slug) => APP_NAMES[slug] || slug.charAt(0).toUpperCase() + slug.slice(1);
async function connectApp(slug, button) {
  if (button) { button.disabled = true; button.textContent = 'Opening…'; }
  try {
    const r = await fetch('/account/apps/connect.json', { method: 'POST', credentials: 'same-origin', body: new URLSearchParams({ app: slug, back: 'chat', chat: parseHash().pid || 'home' }) });  // back to this chat afterwards
    const body = await r.json().catch(() => ({}));
    if (!r.ok || !body.url) throw new Error(body.error || "Couldn't start connecting just now. Try again.");
    location.href = body.url;
  } catch (e) { notify(e.message); if (button) { button.disabled = false; button.textContent = 'Connect'; } }
}
function link(href, label) {
  const app = HOSTED && href.match(CONNECT_RE);
  // A card on its own line (the app's logo and name, then Connect), not a black pill in the middle of a sentence.
  if (app) return html`<span class="connect-card"><img src=${'/app-logos/' + app[1]} alt="" width="22" height="22" loading="lazy"/><span class="connect-name">${appName(app[1])}</span><button class="btn sm connect-app" aria-label=${'Connect ' + appName(app[1])} onClick=${(e) => connectApp(app[1], e.currentTarget)}>Connect</button></span>`;
  return html`<a href=${href} target="_blank" rel="noopener">${label}</a>`;
}
function inline(text) {
  return text.split(/(`[^`\n]+`)/g).map((seg, i) => {
    if (i % 2) { const code = seg.slice(1, -1); return isPath(code) ? fileLink(code, code.replace(/\/$/, '').split('/').pop()) : html`<code>${code}</code>`; }
    const parts = seg.split(LINK_RE);
    return parts.map((part, j) => {
      if (j % 3 === 1) return null;
      if (j % 3 === 2) { const label = parts[j - 1];
        return /^https?:\/\//.test(part) ? link(part, label) : isPath(part) || part.startsWith('/') ? fileLink(part, isPath(label) ? label.replace(/\/$/, '').split('/').pop() : label) : label; }
      return words(part);
    });
  });
}
const cells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
// Quoted lines (> ...) show as a quote, without the marks: Ken quotes drafts that way, ready to copy and paste.
function prose(text) {
  const parts = text.split(/((?:^[ \t]*>.*(?:\n|$))+)/m);  // the quote is its own block: no line break either side
  return parts.map((part, i) => i % 2
    ? html`<blockquote>${prose(part.replace(/^[ \t]*> ?/gm, '').replace(/\n$/, ''))}</blockquote>`
    : tables(parts.length > 1 ? part.replace(i ? /^\n/ : /$^/, '').replace(i < parts.length - 1 ? /\n$/ : /$^/, '') : part));
}
function tables(text) {
  return text.split(/((?:^\|.*\|[ \t]*(?:\n|$)){2,})/m).map((part, i) => {
    const lines = part.trim().split('\n');
    if (i % 2 === 0 || !/^\|[\s:|-]+\|$/.test(lines[1] || '')) return inline(part.replace(/^([ \t]*)[-*][ \t]+(?=\S)/gm, '$1• '));
    return html`<div class="table"><table><thead><tr>${cells(lines[0]).map((c) => html`<th>${inline(c)}</th>`)}</tr></thead>
      <tbody>${lines.slice(2).map((l) => html`<tr>${cells(l).map((c) => html`<td>${inline(c)}</td>`)}</tr>`)}</tbody></table></div>`;
  });
}
function md(text) {
  return String(text || '').split(/```[^\n]*\n?([\s\S]*?)```/g).map((block, i) =>
    i % 2 ? html`<${CodeBox} code=${block.replace(/\n$/, '')}/>` : prose(block));
}
// A code box in a message: its lines wrap (no sideways scrolling on a phone) and Copy takes just what's in it.
function CodeBox({ code }) {
  const [copied, setCopied] = useState(false);
  const copy = () => navigator.clipboard.writeText(code).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }, () => {});
  return html`<div class="code-box"><pre><code>${code}</code></pre><button type="button" class="code-copy" onClick=${copy}>${copied ? 'Copied' : 'Copy'}</button></div>`;
}

// A notes file as a page: headings, bullet and numbered lists and paragraphs, with the same inline markdown.
function doc(text) {
  const blocks = [];
  let list = null, numbered = 0, para = [];
  const flush = () => {
    if (para.length) blocks.push(html`<p>${inline(para.join(' '))}</p>`);
    if (list) blocks.push(numbered ? html`<ol start=${numbered}>${list.map((li) => html`<li>${inline(li)}</li>`)}</ol>` : html`<ul>${list.map((li) => html`<li>${inline(li)}</li>`)}</ul>`);
    para = []; list = null;
  };
  for (const line of String(text || '').split('\n')) {
    const h = line.match(/^(#{1,4})\s+(.*)/), li = line.match(/^\s*(?:[-*]|(\d+)[.)])\s+(.*)/);
    if (h) { flush(); blocks.push(h[1].length === 1 ? html`<h2>${inline(h[2])}</h2>` : html`<h3>${inline(h[2])}</h3>`); }
    else if (li) { if (para.length || (list && !numbered !== !li[1])) { const l = list && !numbered === !li[1] ? list : null; flush(); list = l; } if (!list) numbered = +(li[1] || 0); (list = list || []).push(li[2]); }
    else if (!line.trim()) flush();
    else { if (list) flush(); para.push(line.trim()); }
  }
  flush();
  return blocks;
}

// A whole Markdown file: headings, lists and paragraphs, plus tables and code blocks.
function page(text) {
  return String(text || '').split(/```[^\n]*\n?([\s\S]*?)```/g).map((block, i) => i % 2
    ? html`<pre><code>${block.replace(/\n$/, '')}</code></pre>`
    : block.split(/((?:^\|.*\|[ \t]*(?:\n|$)){2,})/m).map((part, j) => {
      const lines = part.trim().split('\n');
      if (j % 2 === 0 || !/^\|[\s:|-]+\|$/.test(lines[1] || '')) return doc(part);
      return html`<div class="table"><table><thead><tr>${cells(lines[0]).map((c) => html`<th>${inline(c)}</th>`)}</tr></thead>
        <tbody>${lines.slice(2).map((l) => html`<tr>${cells(l).map((c) => html`<td>${inline(c)}</td>`)}</tr>`)}</tbody></table></div>`;
    }));
}

// Keep the chat mounted (including its scroll position and draft), but out of
// the tab order and accessibility tree while a full page covers it.
function usePageOverlay() {
  const page = useRef(null);
  useLayoutEffect(() => {
    const previous = document.activeElement;
    const covered = document.querySelectorAll('.shell > :is(.chat-list, .main):not([inert])');
    covered.forEach((el) => { el.inert = true; });
    page.current.focus({ preventScroll: true });
    return () => {
      covered.forEach((el) => { el.inert = false; });
      previous?.focus({ preventScroll: true });
    };
  }, []);
  return page;
}

// A write-up fills the window like a page to read: back to the chat, its name once, Copy and Finder.
function DocViewer({ file, onClose }) {
  const overlay = usePageOverlay();
  useEffect(() => { const esc = (e) => e.key === 'Escape' && onClose(); addEventListener('keydown', esc); return () => removeEventListener('keydown', esc); }, []);
  const copy = () => navigator.clipboard.writeText(file.text).then(() => notify('Copied.'), () => notify('Couldn’t copy.'));
  const finder = () => window.kenDesktop?.showFile ? window.kenDesktop.showFile(file.path) : window.open(sharedUrl(file.path), '_blank', 'noopener');
  return html`<div ref=${overlay} tabindex="-1" class="doc-viewer" role="dialog" aria-modal="true" aria-label=${file.name}>
    <header>
      <button class="btn ghost sm doc-back" onClick=${onClose}><span class="flip">${Glyph('arrow')}</span>Chat</button>
      <b class="ellipsis" title=${file.path}>${file.name}</b>
      <button class="btn ghost sm" onClick=${copy}>${Icon.copy}Copy</button>
      <button class="btn ghost sm" onClick=${finder}>${window.kenDesktop?.showFile ? 'Show in Finder' : 'Download'}</button>
    </header>
    <div class="doc-scroll"><div class="doc-page">${file.text.trim() ? page(file.text) : 'This file is empty.'}</div></div>
  </div>`;
}

// -------------------------------------------------------------------- icons

const Icon = {
  talk: html`<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4"/></svg>`,
  copy: html`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="12" height="12" rx="2.5"/><path d="M5 15H4.5A1.5 1.5 0 0 1 3 13.5v-9A1.5 1.5 0 0 1 4.5 3h9A1.5 1.5 0 0 1 15 4.5V5"/></svg>`,
  check: html`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>`,
  sun: html`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>`,
  plus: html`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>`,
  clip: html`<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 11.5l-8.6 8.6a5 5 0 01-7.1-7.1l8.6-8.6a3.3 3.3 0 014.7 4.7l-8.6 8.6a1.7 1.7 0 01-2.4-2.4l7.9-7.9"/></svg>`,
  mic: html`<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0014 0M12 18v3"/></svg>`,
  send: html`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7"/></svg>`,
  stop: html`<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>`,
  play: html`<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5.5a1 1 0 0 1 1.5-.86l10 6.5a1 1 0 0 1 0 1.72l-10 6.5A1 1 0 0 1 8 18.5Z"/></svg>`,
  pause: html`<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>`,
  menu: html`<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><rect x="4" y="4" width="7" height="7" rx="2"/><rect x="13" y="4" width="7" height="7" rx="2"/><rect x="4" y="13" width="7" height="7" rx="2"/><rect x="13" y="13" width="7" height="7" rx="2"/></svg>`,
  file: html`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8z"/><path d="M14 3v5h5"/></svg>`,
  close: html`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>`,
};

// ------------------------------------------------------------- small parts

function Chip({ project }) {
  if (!project) return html`<span class="chip" style="background:var(--track);color:var(--ink)">Ken</span>`;
  return html`<span class="chip" style=${{ background: `color-mix(in srgb, ${project.color} 14%, var(--card))`, color: `color-mix(in srgb, ${project.color} 75%, var(--ink))` }}>${project.name}</span>`;
}

const durationLabel = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
const COMMANDS = [['/new', 'Fresh conversation · memory stays'], ['/stop', 'Stop Ken’s current reply'], ['/model', 'See or switch the AI model'], ['/usage', 'How much of your AI plan and memory is used'], ['/coffee', 'Keep this Mac awake'], ['/decaf', 'Let this Mac sleep normally']];
const MAC_ONLY = ['/coffee', '/decaf'];

function waveformPeaks(values, count = 48) {
  // Keep each interval's peak; point-sampling can miss whole words in a note.
  return Array.from({length:count}, (_, i) => {
    const start = Math.floor(i * values.length / count), end = Math.max(start + 1, Math.floor((i + 1) * values.length / count));
    let peak = 0;
    for (let n = start; n < end; n++) peak = Math.max(peak, values[n] || 0);
    return peak;
  });
}

// Bars of a fixed thin width spread across whatever width the wave has (the live one while recording fills the
// composer), so it never stretches into blocks. The live wave fits one bar every 5px of the room it has.
const LIVE_BAR_PITCH = 5;
function Waveform({ stream, peaks = [], onPeak, progress = 0 }) {
  const svg = useRef(null), [liveBars,setLiveBars] = useState(48);
  useLayoutEffect(() => {
    if (!stream || !svg.current) return;
    const fit = () => setLiveBars(Math.max(12, Math.floor((svg.current?.clientWidth || 240) / LIVE_BAR_PITCH)));
    fit(); window.addEventListener('resize', fit);
    return () => window.removeEventListener('resize', fit);
  }, [stream]);
  useEffect(() => {
    if (!stream) return;
    const Audio = window.AudioContext || window.webkitAudioContext;
    if (!Audio) return;
    const context = new Audio(), source = context.createMediaStreamSource(stream), analyser = context.createAnalyser();
    analyser.fftSize = 1024; source.connect(analyser); context.resume().catch(() => {});
    const data = new Float32Array(analyser.fftSize), history = Array(liveBars).fill(0);
    let frame, last = 0;
    const draw = (now) => {
      if (now - last > 50) {
        last = now; analyser.getFloatTimeDomainData(data);
        const rms = Math.sqrt(data.reduce((sum, v) => sum + v * v, 0) / data.length);
        const level = Math.min(1, rms * 5); history.shift(); history.push(level); onPeak?.(level);
        [...(svg.current?.children || [])].forEach((bar, i) => { const height = Math.max(2, Math.sqrt(history[i]) * 26); bar.setAttribute('height', height); bar.setAttribute('y', (32-height)/2); });
      }
      frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => { cancelAnimationFrame(frame); source.disconnect(); context.close().catch(() => {}); };
  }, [stream, liveBars]);
  const bars = stream ? Array(liveBars).fill(0) : waveformPeaks(peaks), peak = Math.max(.001, ...bars);
  return html`<svg ref=${svg} class=${'voice-wave' + (stream ? ' live-wave' : '')} height="32" role="img" aria-label=${stream ? 'Live microphone waveform' : 'Voice recording'}>${bars.map((p,i) => {
    const height = Math.max(2, Math.pow(p / peak, .65) * 26);
    return html`<rect x=${`${(i / bars.length) * 100}%`} y=${(32-height)/2} width="2.5" height=${height} rx="1.25" class=${i / bars.length < progress ? 'played' : ''}/>`;
  })}</svg>`;
}

function VoiceNote({ src, peaks = [], seconds, pending, failed, onRetry, failure, transcript }) {
  const audio = useRef(null), [playing,setPlaying] = useState(false), [position,setPosition] = useState(0), [length,setLength] = useState(seconds || 0);
  // Upload completion and message acknowledgement must not restart playback.
  const source = useRef(src);
  // A recording that can't be played (a Ken in the cloud may not keep it) stays a picture: waveform, length, words.
  const [unplayable,setUnplayable] = useState(false);
  useEffect(()=>{const player=audio.current;return()=>{player?.pause();if(source.current.startsWith('blob:'))URL.revokeObjectURL(source.current);};},[]);
  const play = async () => { try { if (playing) audio.current.pause(); else { if(audio.current.ended)audio.current.currentTime=0; await audio.current.play(); } } catch { setUnplayable(true); } };
  const progress = length ? Math.min(1, position / length) : 0;
  const seek = (e) => { const next = Number(e.target.value); try { audio.current.currentTime=next;setPosition(next); } catch {} };
  return html`<div class="voice-note"><div class="voice-note-row">${!unplayable && html`<button class="voice-play" aria-label=${playing ? 'Pause voice note' : 'Play voice note'} onClick=${play}>${playing ? Icon.pause : Icon.play}</button>`}
    <div class="voice-seek">${peaks.length ? html`<${Waveform} peaks=${peaks} progress=${progress}/>` : html`<div class="voice-track"><span style=${{width:progress*100+'%'}}></span></div>`}${!unplayable && html`<input type="range" min="0" max=${length || 0} step="0.1" value=${position} disabled=${!length} aria-label="Seek voice note" aria-valuetext=${durationLabel(position)+' of '+durationLabel(length)} onInput=${seek}/>`}</div>
    <span class="voice-time">${durationLabel(playing || position > 0 ? position : length)}</span></div>
    <audio ref=${audio} src=${source.current} preload="metadata" onPlay=${(e)=>{document.querySelectorAll('.voice-note audio').forEach(other=>{if(other!==e.currentTarget && !other.paused)other.pause();});setPlaying(true);}} onPause=${()=>setPlaying(false)} onEnded=${()=>{setPlaying(false);setPosition(0);}} onTimeUpdate=${(e)=>setPosition(e.currentTarget.currentTime)} onLoadedMetadata=${(e)=>{if(Number.isFinite(e.currentTarget.duration))setLength(e.currentTarget.duration);}} onError=${()=>setUnplayable(true)}></audio>
    ${transcript ? html`<div class="voice-transcript">${transcript}</div>` : pending && html`<div class="voice-state" role="status"><span class="voice-pending" aria-hidden="true"></span>Listening…</div>`}
    ${failed && html`<div class="voice-error">${failure || 'Couldn’t process this voice note.'} ${/No microphone audio/i.test(failure||'') ? window.kenDesktop?.microphoneSettings && html`<button class="text-action" onClick=${()=>window.kenDesktop.microphoneSettings('input')}>Microphone settings</button>` : html`<button class="text-action" onClick=${onRetry}>Retry voice note</button>`}</div>`}</div>`;
}

function useRecorder(onAudio, toast) {
  const [status,setStatus] = useState('idle'), [stream,setStream] = useState(null), [seconds,setSeconds] = useState(0), [heard,setHeard]=useState(false), [error,setError]=useState('');
  const rec = useRef(null), alive = useRef(true), intent = useRef(false), starting = useRef(false), requestId = useRef(0), peaks = useRef([]), started = useRef(0);
  useEffect(() => () => { alive.current=false; if(rec.current){rec.current.onstop=null;if(rec.current.state!=='inactive')rec.current.stop();rec.current.stream.getTracks().forEach(t=>t.stop());} },[]);
  useEffect(() => { if(status!=='recording')return; const timer=setInterval(()=>setSeconds((Date.now()-started.current)/1000),250);return()=>clearInterval(timer); },[status]);
  const start = async () => {
    if(starting.current || status!=='idle')return;
    starting.current=true;const request=++requestId.current;setStatus('requesting');setError('');setHeard(false);let input;
    // macOS can sit on the permission step (a prompt behind other windows); say what to do.
    const waiting=setTimeout(()=>{if(alive.current && request===requestId.current)setError('Waiting for macOS to allow the microphone. Look for a permission prompt, or turn Ken on in Microphone settings.');},5000);
    try {
      if(window.kenDesktop?.microphonePermission && !await window.kenDesktop.microphonePermission())throw new Error('Microphone access is off. Allow Ken in macOS microphone settings.');
      if(!alive.current || request!==requestId.current)return;
      // Use the browser's normal speech capture, including microphone leveling.
      // Safari with no microphone says "Invalid constraint": say it plainly.
      input=await navigator.mediaDevices.getUserMedia({audio:true}).catch((e)=>{throw e.name==='NotAllowedError'?e:new Error('No microphone was found. Check that one is connected, then try again.');});
      if(!input.getAudioTracks().some(track=>track.readyState==='live'))throw new Error('No working microphone is available. Check your sound input.');
      if(!alive.current || request!==requestId.current){input.getTracks().forEach(t=>t.stop());return;}
      const recorder=new MediaRecorder(input), chunks=[];
      recorder.ondataavailable=e=>{if(e.data.size)chunks.push(e.data);};
      recorder.onstop=()=>{
        input.getTracks().forEach(t=>t.stop());if(!alive.current)return;
        setStream(null);setStatus('idle');
        if(intent.current && chunks.length)onAudio(new Blob(chunks,{type:recorder.mimeType}),peaks.current,(Date.now()-started.current)/1000);
      };
      recorder.onerror=()=>{intent.current=false;input.getTracks().forEach(t=>t.stop());setStream(null);setStatus('idle');toast('Recording stopped. Please try again.');};
      rec.current=recorder;intent.current=false;peaks.current=[];started.current=Date.now();setSeconds(0);setStream(input);recorder.start(250);setStatus('recording');setError('');
    }catch(e){input?.getTracks().forEach(t=>t.stop());if(alive.current && request===requestId.current){setStatus('idle');setError(e.name==='NotAllowedError'?(window.kenDesktop?'Microphone access is off. Allow Ken in macOS microphone settings.':'Microphone access is off. Allow it in your browser’s settings for this site, then try again.'):e.message||'Could not start your microphone.');}}
    finally{clearTimeout(waiting);if(request===requestId.current)starting.current=false;}
  };
  const finish = (send) => {if(status==='requesting'){requestId.current++;starting.current=false;setStatus('idle');setError('');return;}if(rec.current?.state==='recording'){intent.current=send;setStatus('finishing');rec.current.stop();}};
  return {status,stream,seconds,start,finish,heard,error,peak:(p)=>{peaks.current.push(p);if(p>0.0000001)setHeard(true);}};
}

function Composer({ placeholder, onSend, onVoice, onAttach, voice, busy, onStop, toast, draft, dropped, onDraftUsed, selection, clearSelection, storageKey, onTalk, libraryOn }) {
  const savedDraft = (() => { try { return JSON.parse(sessionStorage.getItem('ken-draft:' + storageKey) || '{}'); } catch { return {}; } })();
  const [text, setText] = useState(savedDraft.text || '');
  const [files, setFiles] = useState(savedDraft.files || []);
  (savedDraft.files || []).forEach((name) => ATTACHED.add(name));
  useEffect(() => { sessionStorage.setItem('ken-draft:' + storageKey, JSON.stringify({ text, files })); }, [text, files, storageKey]);
  useEffect(() => { if (draft) { setText(draft.text); onDraftUsed(); requestAnimationFrame(() => ta.current?.focus()); } }, [draft]);
  useEffect(() => {
    if (!selection) return;
    if (selection.pid === storageKey) {
      setText(current => (current ? current + '\n' : '') + selection.text);
      requestAnimationFrame(() => ta.current?.focus());
    }
    clearSelection();
  }, [selection]);
  const [sending, setSending] = useState(false);
  const [libItems, setLibItems] = useState([]); // photos from their Library going with this message
  const [adding, setAdding, attachBox] = usePopover();
  const [picking, setPicking] = useState(false);
  useEffect(() => {
    const take = () => { if (libraryToAttach.items.length) { const got = libraryToAttach.items; libraryToAttach.items = []; setLibItems((have) => [...have, ...got.filter((g) => !have.some((h) => h.id === g.id))]); requestAnimationFrame(() => ta.current?.focus()); } };
    take(); libraryToAttach.watchers.add(take); return () => libraryToAttach.watchers.delete(take);
  }, []);
  const libIndex = useLibraryIndex();
  const sendingRef = useRef(false);
  const [uploading, setUploading] = useState(0);
  const [uploaded, setUploaded] = useState(null);  // a big file's progress, 0 to 1
  const [waiting, setWaiting] = useState(false);  // a big file's upload isn't getting through, and is trying again
  const ta = useRef(null);
  const picker = useRef(null);
  const id = useRef('c' + Math.random().toString(36).slice(2, 8)).current;
  // A voice note takes what's attached with it: one message, so Ken hears the note about those files. Read through a
  // ref, since the recorder keeps the callback from when it started.
  const attached = useRef({}); attached.current = { files, libItems };
  const recorder = useRecorder((blob,peaks,seconds)=>{
    const { files: sentFiles, libItems: sentLib } = attached.current;
    setFiles([]); setLibItems([]);
    onVoice(blob,peaks,seconds,{ files: sentFiles, library: sentLib.length ? sentLib : undefined });
  },toast);
  const recording = recorder.status === 'recording', voiceBusy = recorder.status !== 'idle';
  const [suggest, setSuggest, commandBox] = usePopover();
  const commands = suggest && text.startsWith('/') && !text.includes(' ')
    ? COMMANDS.filter(([name]) => name.startsWith(text) && !(HOSTED && MAC_ONLY.includes(name))) : [];
  const [commandIndex,setCommandIndex]=useState(0);
  useLayoutEffect(() => { setCommandIndex(0); }, [text]);
  useLayoutEffect(() => {
    commandBox.current?.querySelector('[aria-selected=true]')?.scrollIntoView({ block: 'nearest' });
  }, [commandIndex, commands.length]);

  useEffect(() => {
    const el = ta.current;
    if (el && el.offsetParent) { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 200) + 'px'; }  // not while hidden: it would measure 0
  }, [text]);

  const attach = async (list) => {
    if (!onAttach || !list || !list.length) return;
    setUploading((n) => n + 1);
    try {
      const saved = await onAttach([...list], (part, waiting) => { setUploaded(part); setWaiting(!!waiting); });
      setFiles((f) => [...new Set([...f, ...saved])]);
    } catch (e) { toast(e.message); }
    finally { setUploading((n) => n - 1); setUploaded(null); setWaiting(false); }
  };
  useEffect(() => { if (dropped) attach(dropped); }, [dropped]);
  const send = async () => {
    if (recording) { if(recorder.heard && !uploading)recorder.finish(true); return; }
    const t = text.trim();
    if ((!t && !files.length && !libItems.length) || sendingRef.current || uploading || voiceBusy) return;
    const sentFiles = files, sentLib = libItems;
    sendingRef.current = true; setSending(true); setText(''); setFiles([]); setLibItems([]);
    try { await onSend(t, sentFiles, sentLib.length ? sentLib : undefined); }
    catch (e) { toast(e.message); }
    finally { sendingRef.current = false; setSending(false); ta.current?.focus(); }
  };
  const onKey = (e) => {
    if(commands.length && ['ArrowDown','ArrowUp','Tab'].includes(e.key)){e.preventDefault();if(e.key==='Tab')setText(commands[commandIndex][0]+' ');else setCommandIndex((commandIndex+(e.key==='ArrowDown'?1:commands.length-1))%commands.length);return;}
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); if(commands.length && !COMMANDS.some(([c])=>c===text)){setText(commands[commandIndex][0]+' ');}else send(); } };
  const ready = text.trim() || files.length || libItems.length;
  // While recording there's no text box to type in, so the keys go to the recording itself: Enter sends it (as it
  // sends a typed message), Escape cancels. Inputs and buttons in a card keep their own keys.
  const keys = useRef(); keys.current = (e) => {
    if (e.isComposing || e.defaultPrevented || e.target?.closest?.('.kc, [role=dialog], .settings-page')) return;
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
    else if (e.key === 'Escape') { e.preventDefault(); recorder.finish(false); }
  };
  useEffect(() => {
    if (!voiceBusy) return;
    const onKeys = (e) => keys.current(e);
    window.addEventListener('keydown', onKeys);
    return () => window.removeEventListener('keydown', onKeys);
  }, [voiceBusy]);

  return html`<div class="composer-wrap">
    ${recorder.error && html`<div class="mic-error" role="alert">${recorder.error}${window.kenDesktop?.microphoneSettings && html` <button class="text-action" onClick=${()=>window.kenDesktop.microphoneSettings('privacy')}>Microphone settings</button>`}</div>`}
    ${recording && !recorder.heard && recorder.seconds>2 && html`<div class="mic-error" role="status">No sound from your microphone.${window.kenDesktop?.microphoneSettings && html` <button class="text-action" onClick=${()=>window.kenDesktop.microphoneSettings('input')}>Check input</button>`}</div>`}
    ${voiceBusy && html`<div class="rec-keys" aria-hidden="true">Enter to send · Esc to cancel</div>`}
    ${commands.length>0 && html`<div ref=${commandBox} class="command-list" role="listbox" aria-label="Chat commands">${commands.map(([name,description],i)=>html`<button role="option" aria-selected=${i===commandIndex} onClick=${()=>{setText(name+' ');ta.current.focus();}}><b>${name}</b><span>${description}</span></button>`)}</div>`}
    ${uploading > 0 && html`<div class="upload-status" role="status">${uploaded === null ? 'Attaching files…' : waiting ? `Waiting for connection… ${Math.round(uploaded * 100)}% so far. It carries on by itself.` : uploaded >= 1 ? 'Saving on Ken…' : `Uploading… ${Math.round(uploaded * 100)}%`}${uploaded !== null && html`<div class="upload-bar"><span style=${`width:${Math.round(uploaded * 100)}%`}></span></div>`}</div>`}
    ${files.length > 0 && html`<div class="attached">${files.map((f) => html`<span class="filechip">${isImage(f)?html`<img src=${`/api/chats/${storageKey}/files/${encodeURIComponent(f)}`} alt=${f}/>`:Icon.file}${f}
      <button class="x" aria-label=${'Remove ' + f} onClick=${() => setFiles(files.filter((x) => x !== f))}>${Icon.close}</button></span>`)}</div>`}
    ${libItems.length > 0 && html`<div class="attached lib-attached">${libItems.map((it) => { const full = libIndex.get(it.id), pic = full && (full.thumb || libraryPicture.get(full.id)); return html`<span class="lib-chip" title=${it.name}>${pic ? html`<img src=${pic} alt=""/>` : Glyph(it.kind === 'file' ? 'file' : 'photos')}
      <button class="x" aria-label=${it.name ? 'Remove ' + it.name : 'Remove'} onClick=${() => setLibItems(libItems.filter((x) => x.id !== it.id))}>${Icon.close}</button></span>`; })}</div>`}
    ${picking && html`<${LibraryPicker} onClose=${() => setPicking(false)} onPick=${(items) => { setPicking(false); setLibItems((have) => [...have, ...items.map(libItem).filter((g) => !have.some((h) => h.id === g.id))]); ta.current?.focus(); }}/>`}
    <div class="composer" onClick=${(e) => { if (e.target === e.currentTarget) ta.current?.focus(); }}>
      ${voiceBusy ? html`<div class="recording-input"><button class="icon-btn" aria-label="Cancel recording" onClick=${()=>recorder.finish(false)}>${Icon.close}</button>${recorder.status==='requesting' ? html`<span class="recording-wait" role="status">Allow microphone…</span>` : html`<${Waveform} stream=${recorder.stream} onPeak=${recorder.peak}/>`}${recorder.status!=='requesting' && html`<span class="voice-time">${recording && html`<i class="rec-dot" aria-label="Recording"></i>`}${durationLabel(recorder.seconds)}</span>`}</div>` : html`<label class="sr" for=${id}>${placeholder}</label>
      <textarea id=${id} ref=${ta} rows="1" placeholder=${placeholder} value=${text}
        onInput=${(e) => { setText(e.target.value); setSuggest(e.target.value.startsWith('/')); }}
        onFocus=${() => setSuggest(text.startsWith('/'))} onKeyDown=${onKey}></textarea>`}
      ${onAttach && !voiceBusy && html`<span class="pop attach-pop" ref=${attachBox}><button class="icon-btn attach-button" aria-label="Attach" title="Attach" aria-haspopup=${libraryOn ? 'menu' : undefined} aria-expanded=${libraryOn ? adding : undefined} onClick=${() => libraryOn ? setAdding(!adding) : window.kenDesktop?.pickFiles ? window.kenDesktop.pickFiles().then(attach).catch((e) => toast(e.message)) : picker.current.click()}>${Icon.plus}</button>
        ${adding && html`<div class="pop-menu attach-menu" role="menu">
          <button role="menuitem" class="pop-row" onClick=${() => { setAdding(false); setPicking(true); }}>${Glyph('photos')} From your Library</button>
          <button role="menuitem" class="pop-row" onClick=${() => { setAdding(false); window.kenDesktop?.pickFiles ? window.kenDesktop.pickFiles().then(attach).catch((e) => toast(e.message)) : picker.current.click(); }}>${Glyph('file')} Files from this computer</button>
        </div>`}</span>
        <input ref=${picker} type="file" multiple hidden onChange=${(e) => { attach(e.target.files); e.target.value = ''; }} />`}
      ${voice && !voiceBusy && html`<button class="icon-btn" aria-label="Voice" title="Record a voice note" onClick=${recorder.start}>${Icon.mic}</button>`}
      ${onTalk && !voiceBusy && html`<button class="icon-btn talk-button" aria-label="Talk with Ken" title="Talk with Ken (voice mode)" onClick=${onTalk}>${Icon.talk}</button>`}
      ${busy && !ready && !voiceBusy && onStop
        ? html`<button class="icon-btn hot" aria-label="Stop reply" title="Stop this reply" onClick=${() => Promise.resolve(onStop()).catch((e) => toast(e.message))}>${Icon.stop}</button>`
        : (ready || voiceBusy) && html`<button class="icon-btn hot" aria-label="Send" disabled=${recording ? (!recorder.heard || uploading > 0) : (!ready || sending || voiceBusy || uploading > 0)} onClick=${send}>${Icon.send}</button>`}
    </div>
  </div>`;
}

// Copy a message as it reads on screen: plain text, without the markdown marks.
async function copyText(text) {
  if (window.kenDesktop?.copyText) return window.kenDesktop.copyText(text);
  try { await navigator.clipboard.writeText(text); }
  catch { const area = document.createElement('textarea'); area.value = text; document.body.append(area); area.select(); document.execCommand('copy'); area.remove(); }
}
function CopyButton({ from, plain }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => { const el = from.current; if (!el) return; await copyText(plain || el.innerText.trim()); setCopied(true); setTimeout(() => setCopied(false), 1500); };
  return html`<button class="copy-msg" title=${copied ? 'Copied' : 'Copy'} aria-label=${copied ? 'Copied' : 'Copy message'} onClick=${copy}>${copied ? Icon.check : Icon.copy}</button>`;
}

// Shown on the page itself, over everything (a full-screen view inside a message would be held to the message's box).
function OnPage({ children }) {
  const el = useMemo(() => document.createElement('div'), []);
  useEffect(() => { document.body.append(el); return () => { render(null, el); el.remove(); }; }, []);
  useEffect(() => { render(children, el); });
  return null;
}

// A page Ken drew to show them something (canvas.py): live in the message and full screen on a tap. It runs walled in:
// a sandboxed frame with no way to their account, the app or the web (its own rules come first in the page).
function CanvasView({ c }) {
  const [full, setFull] = useState(false), [tall, setTall] = useState(0), inline = useRef(null);
  // The page says how tall it is: the frame fits the drawing, up to what leaves the chat's top bar, the card's title,
  // Ken's reply and the message box in view. Taller than that, it scrolls inside the frame, laid out as it is full screen.
  const room = () => Math.max(240, innerHeight - 340);
  useEffect(() => {
    const heard = (e) => {
      const h = e.data?.kenCanvasHeight;
      if (e.source === inline.current?.contentWindow && Number.isFinite(h)) setTall(Math.max(120, Math.min(h, room())));
    };
    addEventListener('message', heard);
    return () => removeEventListener('message', heard);
  }, []);
  useEffect(() => {
    if (!full) return;
    const key = (e) => e.key === 'Escape' && setFull(false);
    addEventListener('keydown', key);
    return () => removeEventListener('keydown', key);
  }, [full]);
  const frame = (ref, style) => html`<iframe class="canvas-frame" ref=${ref} style=${style} sandbox="allow-scripts" referrerpolicy="no-referrer" title=${c.title} src=${`/api/canvas/${c.id}/page`}></iframe>`;
  return html`<div class="canvas-card">
    <div class="canvas-head"><b>${c.title}</b><button class="text-action" onClick=${() => setFull(true)}>Full screen</button></div>
    ${full ? html`<p class="canvas-note">Showing full screen.</p>` : frame(inline, tall ? `height:${tall}px` : '')}
    ${full && html`<${OnPage}>${html`<div class="canvas-full" role="dialog" aria-label=${c.title}>
      <div class="canvas-head"><b>${c.title}</b><button class="icon-btn" aria-label="Close" onClick=${() => setFull(false)}>${Icon.close}</button></div>${frame(null, '')}</div>`}<//>`}
  </div>`;
}

// Only visible, completed Ken messages need the parser. Keep the transcript on old
// clients, bad data, a failed asset load or a broken component.
function ReplyCard({ ui, fallback, onDraft }) {
  const box = useRef(null);
  const [view, setView] = useState(null);
  const [failed] = useErrorBoundary();
  useEffect(() => {
    let alive = true;
    const load = () => import('/cards/view.js').then(mod => mod.prepare(ui.source))
      .then(result => { if (alive) setView(result); }).catch(() => {});
    const observer = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) { observer.disconnect(); load(); }
    }, { rootMargin: '320px' });
    if (observer) observer.observe(box.current); else load();
    return () => { alive = false; observer?.disconnect(); };
  }, [ui.source]);
  return html`<div ref=${box}>${view && !failed ? html`<${view.Card} data=${view.data} onDraft=${onDraft}/>` : fallback}</div>`;
}

function Message({ m, label, onDraft }) {
  const body = useRef(null);
  const files = m.files || [];
  const ui = m.role === 'ken' && m.ui?.v === 1 && m.ui.lines > 0 ? m.ui : null;
  const [prose, fallback] = useMemo(() => {
    if (!ui) return [m.text];
    const lines = m.text.split('\n');
    return [lines.slice(0, -ui.lines).join('\n').trimEnd(), lines.slice(-ui.lines).join('\n')];
  }, [ui, m.text]);
  const media = useMemo(() => (m.role === 'you' ? [] : mediaIn(prose)), [prose, m.role]);
  const content = useMemo(() => md(m.role === 'you' ? prose : withoutFileLines(prose, media)), [prose, m.role, media]);
  const recording = m.audio || (m.voice && files.some(isAudio) ? {url:`/api/chats/${m.project}/files/${encodeURIComponent(files.find(isAudio))}`,name:files.find(isAudio),...m.voice} : null);
  if (m.role === 'you') {
    return html`<div class="msg you"><div class="stack">
      ${recording && html`<${VoiceNote} key="recording" src=${recording.url} peaks=${recording.peaks} seconds=${recording.seconds} transcript=${m.text} pending=${m.delivery==='listening'} failed=${m.delivery==='voice-failed'} onRetry=${m.retryVoice} failure=${m.voiceError}/>`}
      ${files.filter(f=>!recording || f!==recording.name).map((f) => {
        const url = `/api/chats/${m.project}/files/${encodeURIComponent(f)}`;
        return isAudio(f) ? html`<${VoiceNote} src=${url} peaks=${m.voice?.peaks} seconds=${m.voice?.seconds}/>` : isImage(f)
          ? html`<a class="img" href=${url} target="_blank"><img src=${url} alt=${f} loading="lazy" /></a>`
          : html`<a class="filechip" href=${url} target="_blank">${Icon.file}${f}</a>`;
      })}
      ${m.library?.length > 0 && html`<${LibraryPhotos} items=${m.library}/>`}
      ${m.text && !recording && html`<div class="bubble" ref=${body}>${content}</div>`}
      ${m.via === 'telegram' && html`<div class="msg-from">📱 from Telegram</div>`}
      ${m.via === 'ken' && html`<div class="msg-from">Passed on by Ken</div>`}
      ${m.via === 'stick' && m.role === 'you' && html`<div class="msg-from">🎙️ said into your stick</div>`}
      ${m.via === 'voice' && !m.call && m.role === 'you' && html`<div class="msg-from">🎙️ said on a voice call</div>`}
    </div></div>`;
  }
  // A voice call, after it ended: what was said, folded away.
  if (m.call) {
    const mins = Math.max(1, Math.round((m.call.seconds || 0) / 60));
    return html`<div class="msg talk-log"><details><summary>🎙️ Voice call · ${mins} min</summary>
      <div class="talk-lines">${m.text.split('\n').map((line) => { const [who, ...rest] = line.split(': '); return html`<p><b>${who}</b> ${rest.join(': ')}</p>`; })}</div></details></div>`;
  }
  // A scheduled job's report says what it is, so Ken never seems to talk out of nowhere.
  return html`<div class=${'msg' + (m.error ? ' err' : '') + (m.job ? ' from-job' : '')}>
    ${label && html`<div class="job-label">${m.job.label}${m.job.time && html`<span> · ${m.job.time}</span>`}<a class="text-action" href="#/brain" title="Turn it off or change its time">Change</a></div>`}
    <div class="msg-body"><div class="txt">
    ${m.run_title && html`<div class="from-run">${m.run_status === 'done' ? '✓' : '✕'} ${m.run_title}</div>`}
    ${m.canvas ? html`<${CanvasView} c=${m.canvas}/>` : m.text && html`<div ref=${body}>${content}${ui && html`<${ReplyCard} ui=${ui} fallback=${fallback} onDraft=${onDraft}/>`}</div>`}${m.library?.length > 0 && html`<${LibraryPhotos} items=${m.library}/>`}${m.agent_made && html`<a class="text-action agent-open" href=${'#/p/' + m.agent_made}>Open ›</a>`}${media.map((p) => html`<${Media} key=${p} path=${p}/>`)}</div>${m.text && !m.canvas && html`<${CopyButton} from=${body} plain=${ui && m.text}/>`}</div></div>`;
}

// Every file Ken names is in its message with a Download button; a video, picture or audio file also plays right there.
// (Opened on its own, a file is served sandboxed, where the browser's own player or viewer can't run.)
const MEDIA_RE = /\.(mp4|mov|webm|m4v|png|jpe?g|gif|webp|mp3|wav|m4a|aac|flac|ogg|opus|pdf|zip|docx?|xlsx?|pptx?|csv|txt|srt|key|pages|numbers)$/i;
// A file on a line of its own is one Ken is handing over: any kind gets the button (a Wi-Fi profile showed as a dead path,
// 2026-12-22). A write-up (.md) stays a link, which opens it to read right here.
const HANDED_RE = /^[ \t]*(?:[-*•][ \t]+)?(?:`((?:~|\/)[^`\n]+)`|((?:~|\/)[^\s`]+))[ \t]*$/gm;
function mediaIn(text) {
  const found = [], names = new Set();
  const add = (p, any) => { const name = p.split('/').pop(); if ((any === true ? !/\.(md|markdown)$/i.test(p) && !p.endsWith('/') : MEDIA_RE.test(p)) && isPath(p) && !names.has(name)) { names.add(name); found.push(p); } };
  for (const [, code] of String(text || '').matchAll(/`([^`\n]+)`/g)) add(code);
  for (const [, , target] of String(text || '').matchAll(LINK_RE)) add(target.trim());
  for (const [p] of String(text || '').replace(/`[^`\n]+`/g, '').matchAll(PATH_RE)) add(p);
  for (const [, code, bare] of String(text || '').matchAll(HANDED_RE)) add((code || bare).trim(), true);
  return found.slice(0, 6);
}
// A line that only names a file shown below as a card (`/home/…/report.pdf`) says nothing to them: it goes.
function withoutFileLines(text, shown) {
  if (!shown.length) return text;
  return String(text || '').split('\n').filter((line) => {
    const p = line.trim().replace(/^[-*•]\s+/, '').replace(/^`([^`]+)`$/, '$1').trim();
    return !shown.includes(p);
  }).join('\n').replace(/\n{3,}/g, '\n\n').trim();
}
function Media({ path }) {
  const [gone, setGone] = useState(false);
  const [plain, setPlain] = useState(false);  // the stored copy didn't play: Ken's own, as before
  if (gone) return null;
  const url = sharedUrl(path), name = path.split('/').pop();
  const asked = `path=${encodeURIComponent(path)}`;
  const watch = plain ? url : watchUrl(asked, url);
  // Saving it is one tap: the browser's own video menu has no Save in Safari, and a picture opens instead of downloading.
  return html`<div class="msg-media">${/\.(mp4|mov|webm|m4v)$/i.test(name)
    ? html`<video src=${watch} poster=${posterUrl(asked)} controls preload="metadata" playsinline onError=${() => watch !== url ? setPlain(true) : setGone(true)}></video>`
    : isAudio(name) ? html`<audio src=${url} controls preload="metadata" onError=${() => setGone(true)}></audio>`
    : /\.(png|jpe?g|gif|webp)$/i.test(name) ? html`<img src=${url} alt=${name} loading="lazy" onError=${() => setGone(true)}/>`
    : html`<a class="file-card" href=${url + '&download'} download=${name} title="Download">${Icon.file}<span class="file-card-name">${name}</span><span class="file-card-get">${Glyph('download')} Download</span></a>`}
    ${(isAudio(name) || /\.(mp4|mov|webm|m4v|png|jpe?g|gif|webp)$/i.test(name)) && html`<a class="media-save" href=${url + '&download'} download=${name}>${Glyph('download')} Download</a>`}</div>`;
}

// Text arrives in bursts; reveal it at a steady pace that catches up with each burst.
function useSmooth(text) {
  const [shown, setShown] = useState(0), target = useRef(text);
  target.current = text;
  useEffect(() => { let frame; const tick = () => { setShown((n) => { const t = target.current.length; return n > t ? 0 : n + Math.ceil((t - n) / 6); }); frame = requestAnimationFrame(tick); }; frame = requestAnimationFrame(tick); return () => cancelAnimationFrame(frame); }, []);
  return text.slice(0, shown);
}

function Live({ stream, activity, onStop }) {
  const text = useSmooth(stream || '');
  // Never a spinner without end: Ken stops an AI that doesn't answer within two minutes and says so; if this
  // screen hears nothing for longer than that, it says so too and offers Stop.
  const [waited, setWaited] = useState(0);
  useEffect(() => { setWaited(0); const started = Date.now(); const t = setInterval(() => setWaited(Date.now() - started), 5000); return () => clearInterval(t); }, [stream, activity]);
  const label = activity || (stream ? 'Writing…' : waited > 150000 ? 'This is taking longer than it should' : waited > 30000 ? 'Still thinking…' : 'Thinking…');
  // The status line sticks to the bottom of the view, so it stays visible under a long answer.
  const status = html`<div class="typing" role="status"><span class="pulse"></span><span class="ellipsis">${label}</span>${!stream && !activity && waited > 150000 && onStop && html` <button class="text-action" onClick=${onStop}>Stop</button>`}</div>`;
  return stream ? html`<div class="msg"><div class="txt live">${md(text)}</div></div>${status}` : status;
}

// ----------------------------------------------------------------- approvals

const VERB = { email: 'Send', post: 'Post', merge: 'Merge', spend: 'Approve spend', other: 'Approve' };
const KIND = { email: 'Email', post: 'Post', merge: 'Merge & ship', spend: 'Spend', other: 'Needs your OK' };

function ApprovalCard({ a, project, toast }) {
  const [editing, setEditing] = useState(false);
  const [body, setBody] = useState(a.body);
  const [busy, setBusy] = useState(false);
  const decide = async (decision) => {
    setBusy(true);
    try {
      await api(`/api/approvals/${a.id}`, { json: { decision, body: editing ? body : undefined }, timeout: 120000 });
      toast(decision === 'approve' ? `Approved. ${project ? project.name : 'Ken'} is on it.` : 'Skipped.');
    } catch (e) { toast(e.message); setBusy(false); }
  };
  return html`<article class="card approval">
    <div class="row meta"><${Chip} project=${project} /><span>${KIND[a.kind] || KIND.other}</span><span style="margin-left:auto">${clock(a.created)}</span></div>
    <div class="title">${a.title}</div>
    ${editing
      ? html`<label class="sr" for=${'edit-' + a.id}>Edit before approving</label><textarea id=${'edit-' + a.id} value=${body} onInput=${(e) => setBody(e.target.value)}></textarea>`
      : a.body && html`<div class="well">${md(a.body)}</div>`}
    ${a.next && !editing && html`<div class="meta">Then: ${a.next}</div>`}
    <div class="row">
      <button class="btn primary" disabled=${busy} onClick=${() => decide('approve')}>${VERB[a.kind] || 'Approve'}</button>
      ${editing
        ? html`<button class="btn" disabled=${busy} onClick=${() => { setEditing(false); setBody(a.body); }}>Cancel edit</button>`
        : html`<button class="btn" disabled=${busy} onClick=${() => setEditing(true)}>Edit</button>`}
      <button class="btn ghost" disabled=${busy} onClick=${() => decide('skip')}>Skip</button>
    </div>
  </article>`;
}

// ---------------------------------------------------------------------- runs

const elapsed = (run) => { const a = ago(run.started || run.created); return a === 'now' ? '<1m' : a; };
const stopRun = async (id, toast) => { try { await api(`/api/runs/${id}/stop`, { json: {} }); toast('Stopping…'); } catch (e) { toast(e.message); } };

// A background job in the chat, where it was started. It stays there after it ends, saying how it ended; Open shows
// what it did. Only a running one has Stop.
const RUN_ENDED = { done: '✓ Done', stopped: '■ Stopped', failed: '✕ Didn’t finish' };
// A job stopped by the AI plan's usage limit is paused, not failed: it picks up by itself after the reset.
const resumesAt = (ts) => {
  if (!(ts > 0)) return 'soon';
  const d = new Date(ts * 1000), hm = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return d.toDateString() === new Date().toDateString() ? hm : `${d.toLocaleDateString([], { weekday: 'short' })} ${hm}`;
};
const resumeRun = async (id, toast) => { try { await api(`/api/runs/${id}/resume`, { json: {} }); toast('Resuming…'); } catch (e) { toast(e.message); } };
function RunCard({ run, project, openRun, toast, showProject = true }) {
  if (run.status === 'paused') return html`<div class="card run paused">
    <div class="run-text">
      <div class="title ellipsis">${run.title}</div>
      <div class="run-step ellipsis">${showProject && project ? project.name + ' · ' : ''}⏸ Paused (limit), resumes at ${resumesAt(run.resume_at)}</div>
    </div>
    <div class="run-actions">
      <button class="text-action" onClick=${() => openRun(run.id)}>Open</button>
      <button class="text-action" onClick=${() => resumeRun(run.id, toast)}>Resume now</button>
      <button class="text-action" onClick=${() => stopRun(run.id, toast)}>Cancel</button>
    </div>
  </div>`;
  if (RUN_ENDED[run.status]) return html`<div class="card run ended">
    <div class="run-text">
      <div class="title ellipsis">${run.title}</div>
      <div class="run-step ellipsis">${showProject && project ? project.name + ' · ' : ''}${RUN_ENDED[run.status]} · ${ago(run.finished || run.created)}</div>
    </div>
    <div class="run-actions"><button class="text-action" onClick=${() => openRun(run.id)}>Open</button></div>
  </div>`;
  const step = run.status === 'queued' ? 'Waiting for room on this computer' : run.activity || 'Working';
  return html`<div class="card run">
    <span class="run-dot" aria-hidden="true"></span>
    <div class="run-text">
      <div class="title ellipsis">${run.title}</div>
      <div class="run-step ellipsis" key=${step}>${showProject && project ? project.name + ' · ' : ''}${step} · ${elapsed(run)}</div>
    </div>
    <div class="run-actions">
      <button class="text-action" onClick=${() => openRun(run.id)}>Watch</button>
      <button class="text-action" onClick=${() => stopRun(run.id, toast)}>Stop</button>
    </div>
  </div>`;
}

// While background jobs run in this chat, a small pill pinned under the top bar: "⏳ 2 running · Turkish dub · 1m 20s ›".
// Tap it for each job's latest step and a Stop. It follows the live events (/api/today is asked again on each one), and
// is gone once nothing runs; a finished job's result still comes into the chat as before.
const runClock = (ts) => {
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor(s / 60) % 60}m`;
};

function RunningPill({ runs, toast, onOpen }) {
  const [open, setOpen] = useState(false), [stopping, setStopping] = useState({}), [, setNow] = useState(0);
  const box = useRef(null), any = runs.length > 0;
  useEffect(() => {
    if (!any) { setOpen(false); return; }
    const t = setInterval(() => setNow((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [any]);
  useLayoutEffect(() => {  // at once, so a tap elsewhere right after opening still closes it
    if (!open) return;
    const away = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const key = (e) => { if (e.key === 'Escape') setOpen(false); };
    addEventListener('pointerdown', away); addEventListener('keydown', key);
    return () => { removeEventListener('pointerdown', away); removeEventListener('keydown', key); };
  }, [open]);
  if (!any) return null;
  const list = [...runs].sort((a, b) => b.created - a.created), first = list[0];
  const since = (r) => runClock(r.started || r.created);
  const stop = async (id) => {
    setStopping((s) => ({ ...s, [id]: true }));
    try { await api(`/api/runs/${id}/stop`, { json: {} }); } catch (e) { setStopping((s) => ({ ...s, [id]: false })); toast(e.message); }
  };
  return html`<div class="running" ref=${box}>
    <button class="running-pill" aria-expanded=${open} aria-label=${list.length > 1 ? `${list.length} running. Show jobs` : `Watch ${first.title}`} onClick=${() => list.length === 1 && onOpen ? onOpen(first.id) : setOpen(!open)}>
      <span aria-hidden="true">⏳</span>${list.length > 1 && html`<b>${list.length} running</b><span class="sep">·</span>`}<span class="ellipsis">${first.title}</span><span class="sep">·</span><span class="t">${since(first)}</span><span class="chev" aria-hidden="true">›</span>
    </button>
    ${open && html`<div class="running-list" role="dialog" aria-label="Running jobs">${list.map((r) => html`<div class="running-item" key=${r.id}>
      <button class="run-text run-open" title="Watch" onClick=${() => { setOpen(false); onOpen?.(r.id); }}><div class="title ellipsis">${r.title}</div><div class="run-step ellipsis" key=${r.activity}>${r.status === 'queued' ? 'Waiting for room on this computer' : r.activity || 'Working'}</div></button>
      <span class="t">${since(r)}</span>
      <button class="btn sm" disabled=${!!stopping[r.id]} onClick=${() => stop(r.id)}>${stopping[r.id] ? 'Stopping…' : 'Stop'}</button>
    </div>`)}</div>`}
  </div>`;
}

function DoneItem({ run, project, openRun }) {
  const mark = run.status === 'done' ? html`<span class="ok">✓</span>` : run.status === 'stopped' ? html`<span class="meta">■</span>` : run.status === 'paused' ? html`<span class="meta">⏸</span>` : html`<span class="bad">✕</span>`;
  return html`<button class="done-item" onClick=${() => openRun(run.id)}>
    ${mark}
    <span class="t"><span>${run.title}</span><span class="s ellipsis">${project ? project.name + ' · ' : ''}${firstLine(run.summary)}</span></span>
    <span class="meta">${ago(run.finished || run.created)}</span>
  </button>`;
}

// A job's full log (every step with its time, errors and the report) and where it got to, readable at phone width.
function JobLog({ url, tick }) {
  const [data, setData] = useState(null), [error, setError] = useState('');
  useEffect(() => { api(url).then((d) => { setData(d); setError(''); }).catch((e) => setError(e.message)); }, [url, tick]);
  if (error) return html`<p class="np-help">${error}</p>`;
  if (!data) return html`<p class="np-help">Loading…</p>`;
  if (!data.log) return html`<p class="np-help">No log yet. Jobs keep one from now on.</p>`;
  const st = data.state || {}, files = st.files_changed || [];
  return html`<div class="joblog-wrap">
    <div class="joblog-state">
      ${st.status && html`<div><b>Status</b> ${st.status === 'paused' ? `paused (limit), resumes at ${resumesAt(st.resume_at)}` : st.status}</div>`}
      ${st.last_progress && html`<div><b>Last progress note</b> ${st.last_progress}</div>`}
      ${files.length > 0 && html`<div><b>Files changed</b> ${files.slice(-8).map((f) => f.split('/').pop()).join(', ')}</div>`}
      <div class="meta joblog-path">${data.path}</div>
    </div>
    <pre class="joblog">${data.log}</pre>
  </div>`;
}

function RunDrawer({ rid, projects, tick, onClose, toast }) {
  const [run, setRun] = useState(null), [failed, setFailed] = useState(''), [showLog, setShowLog] = useState(false);
  const logRef = useRef(null);
  useEffect(() => { api(`/api/runs/${rid}`).then((r) => { setRun(r); setFailed(''); }).catch((e) => { setFailed(e.message); toast(e.message); }); }, [rid, tick]);
  useEffect(() => { if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight; }, [run && run.events.length]);
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    addEventListener('keydown', onKey);
    return () => removeEventListener('keydown', onKey);
  }, []);
  const project = run && projects.find((p) => p.id === run.project);
  const active = run && (run.status === 'running' || run.status === 'queued');
  const paused = run && run.status === 'paused';
  const steps = run ? run.events.filter((e) => e.type === 'run.tool' || (e.type === 'run.text' && (active || e.text.trim() !== (run.summary || '').trim()))) : [];
  return html`<div class="scrim" onClick=${(e) => e.target === e.currentTarget && onClose()}>
    <aside class="drawer" role="dialog" aria-label="Run">
      <header>
        <div style="flex:1;min-width:0">
          <div class="row meta"><${Chip} project=${project} /><span>${run ? (active ? 'running · ' + elapsed(run) : paused ? `paused (limit) · resumes at ${resumesAt(run.resume_at)}` : run.status) : ''}</span></div>
          <h2>${run ? run.title : failed ? 'Couldn’t load this job' : 'Loading…'}</h2>
        </div>
        <button class="icon-btn" aria-label="Close" onClick=${onClose}>${Icon.close}</button>
      </header>
      ${showLog ? html`<div class="log"><${JobLog} url=${`/api/runs/${rid}/log`} tick=${tick}/></div>` : html`<div class="log" ref=${logRef}>
        ${steps.map((e) => (e.type === 'run.tool' ? html`<div class="mono">› ${e.text}</div>` : html`<div class="text">${md(e.text)}</div>`))}
        ${active && html`<${Live} activity=${run.activity} />`}
        ${run && !active && run.summary && html`<div class="card result"><div class="meta">${paused ? 'Paused' : 'Result'}</div><div>${md(run.summary)}</div></div>`}
      </div>`}
      ${run && html`<footer class="row">
        <button class="btn ghost" onClick=${() => setShowLog(!showLog)}>${showLog ? 'Steps' : 'Full log'}</button>
        ${active && html`<button class="btn" onClick=${() => stopRun(rid, toast)}>Stop this run</button>`}
        ${paused && html`<button class="btn primary" onClick=${() => resumeRun(rid, toast)}>Resume now</button><button class="btn" onClick=${() => stopRun(rid, toast)}>Cancel</button>`}
      </footer>`}
    </aside>
  </div>`;
}

// -------------------------------------------------------------------- modals

function Modal({ title, children, onClose, wide, className, closeX }) {
  const box = useRef(null);
  useEffect(() => {
    const previous = document.activeElement;
    const focusable = () => [...box.current.querySelectorAll('button:not(:disabled), a[href], input:not(:disabled), textarea, select:not(:disabled)')];
    // Start in the first text field, if any; otherwise on the dialog itself, so no button wears a focus ring.
    const field = box.current.querySelector('[autofocus]:not(:disabled)') || box.current.querySelector('input:not([type=checkbox]):not([type=time]):not(:disabled), textarea');
    (field || box.current).focus();
    const onKey = (e) => {
      if (e.key === 'Escape') onClose();
      if (e.key === 'Tab') {
        const items = focusable(), first = items[0], last = items[items.length - 1];
        if (!first) { e.preventDefault(); return; }
        if (e.shiftKey && (document.activeElement === first || document.activeElement === box.current)) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    addEventListener('keydown', onKey);
    return () => { removeEventListener('keydown', onKey); if (previous && previous.isConnected) previous.focus(); };
  }, []);
  return html`<div class="scrim center" onClick=${(e) => e.target === e.currentTarget && onClose()}>
    <div ref=${box} tabindex="-1" class=${'modal' + (wide ? ' wide' : '') + (className ? ' ' + className : '')} role="dialog" aria-modal="true" aria-label=${title}>${closeX && html`<button class="modal-x" aria-label="Close" onClick=${onClose}><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>`}<h2>${title}</h2>${children}</div>
  </div>`;
}

// ---------------------------------------------------------------- desktop UI
function Glyph(name) {
  const paths = {
    home: 'M3 10 12 3 21 10M5 9v11h5v-6h4v6h5V9',
    mail: 'M4 6h16v12H4zM4 7l8 6 8-6',
    calendar: 'M4 6h16v14H4zM4 10h16M8 3v5M16 3v5',
    chat: 'M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-2 2V11.5a9.5 9.5 0 0 1 19 0Z',
    folder: 'M3 7V5h7l2 3h9v12H3V7Z',
    browser: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3c5 6 5 12 0 18-5-6-5-12 0-18Z',
    settings: 'm9 3-1 3-3 1-2 5 2 5 3 1 1 3h6l1-3 3-1 2-5-2-5-3-1-1-3H9ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
    arrow: 'M5 12h14m-6-6 6 6-6 6',
    file: 'M14 3H5v18h14V8l-5-5Zm0 0v5h5M8 12h8M8 16h6',
    folder: 'M3 6h6l2 2h10v11H3z',
    download: 'M12 4v11m-5-5 5 5 5-5M5 20h14',
    photos: 'M4 5h16v14H4zM4 16l5-5 4 4 2-2 5 5M15 9.5a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0Z',
    plus: 'M12 5v14M5 12h14',
    play: 'M8 5v14l11-7z',
    trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
  };
  return html`<svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${paths[name] || paths.file}/></svg>`;
}
const fileUrl = (f) => `/api/chats/${f.project}/files/${encodeURIComponent(f.name)}`;
const isVideo = (name) => /\.(mp4|webm|mov)$/i.test(name);
const isAudio = (name) => /\.(mp3|wav|m4a|ogg|oga|opus|flac|aac|aiff?)$/i.test(name) || /^voice-.*\.webm$/i.test(name);
const isText = (name) => /\.(txt|md|csv|json|log|py|js|css|html)$/i.test(name);
const bytes = (n) => n < 1024 ? n + ' B' : n < 1024 * 1024 ? Math.round(n / 1024) + ' KB' : n < 1024 ** 3 ? (n / 1024 / 1024).toFixed(1) + ' MB' : (n / 1024 ** 3).toFixed(1) + ' GB';

function ChatVideo({ file }) {
  const [plain, setPlain] = useState(false);
  const asked = `pid=${encodeURIComponent(file.project)}&name=${encodeURIComponent(file.name)}`;
  const url = fileUrl(file), watch = plain ? url : watchUrl(asked, url);
  return html`<video src=${watch} poster=${posterUrl(asked)} controls onError=${() => watch !== url && setPlain(true)}></video>`;
}

function PreviewModal({ file, onClose, toast }) {
  const [text, setText] = useState(null);
  useEffect(() => {
    let alive = true;
    if (isText(file.name)) api(`/api/chats/${file.project}/preview/${encodeURIComponent(file.name)}`).then((r) => alive && setText(r)).catch((e) => alive && setText({ text: e.message }));
    return () => { alive = false; };
  }, [file]);
  return html`<${Modal} title=${file.name} onClose=${onClose}>
    <div class="file-preview">${isImage(file.name) ? html`<img src=${fileUrl(file)} alt=${file.name} />` : isVideo(file.name) ? html`<${ChatVideo} file=${file}/>` : isAudio(file.name) ? html`<audio src=${fileUrl(file)} controls></audio>` : isText(file.name) ? html`<pre>${text ? text.text : 'Loading preview…'}</pre>${text && text.truncated && html`<p class="meta">Preview shortened. Download the full file below.</p>`}` : html`<div class="document-art">${Glyph('file')}</div><p>Download this file to open it in your usual app.</p>`}</div>
    <div class="row"><a class="btn primary download-btn" href=${fileUrl(file)} download=${file.name}>Download</a><button class="btn" onClick=${() => { onClose(); location.hash = file.project === 'home' ? '#/conversations' : '#/p/' + file.project; }}>Talk about this</button><button class="btn ghost" onClick=${onClose}>Close</button></div>
  <//>`;
}

// Ken is switched off (Settings → Turn Ken off): nothing runs until they turn it back on, here.
function KenOff({ toast }) {
  const [busy, setBusy] = useState(false);
  const on = async () => { setBusy(true); try { await api('/api/power', { json: { on: true } }); } catch (e) { toast(e.message); setBusy(false); } };
  return html`<section class="conversation-body"><div class="starting ken-off"><img src="/ken.svg" alt=""/>
    <h2>Ken is off</h2><p class="quiet-copy">Nothing runs: no replies, briefs or jobs. Your plan, memory and files are kept.</p>
    <button class="btn primary" disabled=${busy} onClick=${on}>${busy ? 'Turning on…' : 'Turn Ken on'}</button></div></section>`;
}

// Ken AI credits out: one clear way on, and one quiet link for people who already pay for Claude or ChatGPT.
// Free trial: a plan (they come with credits). Paid plan: add credits (a bigger plan lives in Plan & billing).
function CreditChoices({ onConnect, usage }) {
  const paid = !!usage?.topup_url;
  return html`<div class="credit-choices">
    ${!paid && html`<p class="credit-why">Plans start at $9 a month and include AI credits.</p>`}
    <div class="msg-actions">${paid ? html`<a class="btn primary sm" href=${usage.topup_url}>Add credits</a>` : html`<a class="btn primary sm" href="/account/plans">Pick a plan</a>`}</div>
    <button class="text-action credit-own" onClick=${() => onConnect('claude')}>Already pay for Claude or ChatGPT? Use that instead.</button>
  </div>`;
}

function ChatPage({ pid, emoji, seenTs, chat, data, files, stream, activity, voice, toast, onPreview, draft, onDraftUsed, openRun, projects, onSend, onVoice, choices, onChoice, voiceSetup, loadError, onReload, onAIAccounts, onConnect, onTalk, usage, libraryOn }) {
  const thread = useRef(null);
  const [examples] = useState(someExamples);
  const [selection, setSelection] = useState(null);
  const [dragging, setDragging] = useState(false);
  // Drop files anywhere in the window, or paste them, to attach to the message.
  useEffect(() => {
    let depth = 0;
    const covered = () => thread.current?.closest('[inert]') || document.querySelector('.scrim, .talk, .canvas-full, .lib-viewer');
    const files = (e) => {
      if (![...(e.dataTransfer?.types || [])].includes('Files')) return false;
      if (!covered()) return true;
      e.preventDefault(); // don't navigate to a dropped file over a dialog
      return false;
    };
    const enter = (e) => { if (files(e)) { e.preventDefault(); depth++; setDragging(true); } };
    const over = (e) => { if (files(e)) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; } };
    const leave = (e) => { if (files(e) && --depth <= 0) { depth = 0; setDragging(false); } };
    const drop = (e) => { if (!files(e)) return; e.preventDefault(); depth = 0; setDragging(false); if (e.dataTransfer.files.length) setDropped([...e.dataTransfer.files]); };
    const paste = (e) => { if (covered()) return; const list = [...(e.clipboardData?.files || [])]; if (list.length) { e.preventDefault(); setDropped(list); } };
    const events = { dragenter: enter, dragover: over, dragleave: leave, drop, paste };
    for (const [name, fn] of Object.entries(events)) addEventListener(name, fn);
    return () => { for (const [name, fn] of Object.entries(events)) removeEventListener(name, fn); };
  }, []);
  const [dropped, setDropped] = useState(null);
  const messages = chat ? chat.messages : [];
  // A reply that failed (the AI was out, refused or didn't answer): try the same message again, or use another AI.
  const last = messages[messages.length - 1], failed = last && last.role === 'ken' && last.error && last.action;
  const [retrying, setRetrying] = useState(false);
  useEffect(() => setRetrying(false), [last?.id]);
  const retry = () => { setRetrying(true); api(`/api/chats/${pid}/retry`, { json: {} }).catch((e) => { setRetrying(false); toast(e.message); }); };
  const stop = () => api(`/api/chats/${pid}/stop`, { json: {} }).catch((e) => toast(e.message));
  // Their messages Ken hasn't read yet: sent while it was busy, they wait for its next step. Under the newest one,
  // Send now makes Ken stop what it's on and read them (Stop is different: it ends the work and they go unanswered).
  // An older Ken says nothing about what waits, and then nothing shows.
  const queued = (chat && chat.queued) || [], lastQueued = queued[queued.length - 1];
  const [hurrying, setHurrying] = useState(0);
  const sendNow = (id) => { setHurrying(id); api(`/api/chats/${pid}/now`, { json: {} }).catch((e) => { setHurrying(0); toast(e.message); }); };
  const clearedAt = chat ? chat.cleared_at || 0 : 0;
  const busy = chat && chat.busy;
  const byId = Object.fromEntries(projects.map((p) => [p.id, p]));
  const approvals = data ? data.approvals.filter((a) => a.project === pid) : [];
  const runs = data ? data.running.filter((r) => r.project === pid) : [];
  const ended = data ? (data.done || []).filter((r) => r.project === pid && r.created > clearedAt && !runs.some((x) => x.id === r.id)) : [];
  const timeline = [
    ...messages.map((m, i) => ({ t: m.ts, key: 'm' + (m.client_id || m.id), mine: m.role === 'you', el: html`<${Message} m=${m} onDraft=${text => setSelection({ text, pid })} label=${m.job && messages[i - 1]?.job?.at !== m.job.at}/>${m.note && m.action === 'credits' && html`<${CreditChoices} onConnect=${onConnect} usage=${usage}/>`}${queued.includes(m.id) && html`<div class="delivery" role="status">${hurrying === m.id ? 'Sending…' : 'Queued'}${m.id === lastQueued && hurrying !== m.id && html` · <button class="text-action" title="Stop what Ken is doing and have it read this now" onClick=${() => sendNow(m.id)}>Send now</button>`}</div>`}${m.delivery === 'failed' && !m.audio && html`<div class="delivery" role="status">Couldn’t send. <button class="text-action" onClick=${() => onSend(m.text, m.files, m.client_id, undefined, m.library).catch((e) => toast(e.message))}>Retry</button></div>`}` })),
    ...approvals.map((a) => ({ t: a.created, key: 'a' + a.id, el: html`<${ApprovalCard} a=${a} project=${byId[a.project]} toast=${toast}/>` })),
    ...[...runs, ...ended].map((r) => ({ t: r.created, key: 'r' + r.id, el: html`<${RunCard} run=${r} project=${byId[r.project]} openRun=${openRun} toast=${toast} showProject=${r.project !== 'home'}/>` })),
    // A file nobody's message names (one Ken made) shows as its own card, but only against the whole chat: the copy
    // kept from last time has only the last messages, so a file sent with an older one would show, then vanish once
    // the chat came in (2026-12-07). And only from the first message shown on: older ones belong to earlier history.
    ...(chat && !chat.cached ? files : []).filter((f) => f.mtime > clearedAt && f.mtime >= (messages[0]?.ts || 0) && !ATTACHED.has(f.name) && !messages.some((m) => (m.files || []).includes(f.name))).map((f) => ({ t: f.mtime, key: 'f' + f.name, el: html`<button class="chat-file" onClick=${() => onPreview(f)}>${Icon.file}<span><b>${f.name}</b><small>${bytes(f.size)} · Open preview</small></span><span class="file-arrow">↗</span></button>` })),
  ].sort((a, b) => a.t - b.t);
  // One continuous conversation, never a blank page. Opening a chat lands on the first unread
  // reply, or the end. Sending brings your message into view at the bottom. While Ken replies the
  // view follows, but stops once the start of the reply reaches the top, so you read it from the
  // start. Scroll up and it leaves you alone; "New reply" takes you back down.
  const following = useRef(true), placed = useRef(false), reply = useRef(null), seen = useRef({ n: 0, stream: '' });
  const [below, setBelow] = useState(false);
  const lastMine = () => [...timeline].reverse().find((item) => item.mine)?.key;
  const sent = () => { following.current = true; reply.current = { after: lastMine() }; setBelow(false); };
  const atEnd = (box) => box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  const toEnd = () => { const box = thread.current; if (box) { following.current = true; setBelow(false); box.scrollTo({ top: box.scrollHeight, behavior: 'smooth' }); } };
  // Follow (or land) again whenever the conversation changes height on its own: pictures and videos finishing
  // loading, a cached chat swapped for the fresh one. Otherwise the view stops partway up and you scroll down yourself.
  const place = useRef(() => {});
  useEffect(() => {
    const box = thread.current, inner = box && box.firstElementChild;
    if (!inner || typeof ResizeObserver === 'undefined') return;
    const watch = new ResizeObserver(() => place.current());
    watch.observe(inner);
    return () => watch.disconnect();
  }, []);
  useLayoutEffect(() => { place.current = pin; pin(); });
  function pin() {
    const box = thread.current;
    if (!box || !chat) return;
    const offset = (el) => el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
    if (!placed.current) {
      placed.current = true;
      const unread = seenTs && messages.find((m) => m.role === 'ken' && m.ts > seenTs);
      const el = unread && box.querySelector(`[data-key="${CSS.escape('m' + (unread.client_id || unread.id))}"]`);
      if (el && offset(el) + el.offsetHeight > box.clientHeight) { box.scrollTop = offset(el) - 16; following.current = atEnd(box); }
      else box.scrollTop = box.scrollHeight;
    } else if (following.current) {
      if (reply.current && !reply.current.key && lastMine() !== reply.current.after) reply.current = { key: lastMine() };
      const mine = reply.current?.key && box.querySelector(`[data-key="${CSS.escape(reply.current.key)}"]`);
      const stop = mine ? offset(mine) + mine.offsetHeight - 16 : Infinity; // where the reply starts
      const target = box.scrollHeight - box.clientHeight;
      if (target > stop) { box.scrollTop = Math.max(box.scrollTop, stop); following.current = false; }
      else box.scrollTop = target;
    }
    const grew = timeline.length !== seen.current.n || (stream || '') !== seen.current.stream;
    seen.current = { n: timeline.length, stream: stream || '' };
    if (grew && !atEnd(box) && !following.current && !below) setBelow(true);
  }
  // Scrolling up yourself always wins over following.
  const leave = () => { following.current = false; };
  return html`<section class=${'conversation-body' + (runs.length ? ' has-running' : '')} aria-label="Conversation"
>
    <${RunningPill} runs=${runs} toast=${toast} onOpen=${openRun}/>
    <div class="scroll" ref=${thread} onWheel=${(e) => e.deltaY < 0 && leave()} onTouchMove=${leave} onKeyDown=${(e) => ['ArrowUp', 'PageUp', 'Home'].includes(e.key) && leave()}
      onScroll=${() => { if (thread.current && atEnd(thread.current)) { following.current = true; setBelow(false); } }}>
      <div class="thread conversation-thread">
        ${!chat && (loadError ? html`<p class="quiet-copy" role="alert">Couldn’t load your conversation. ${loadError} <button class="text-action" onClick=${onReload}>Try again</button></p>`
          : html`<div class="chat-skeleton" role="status" aria-label="Loading your conversation"><i class="you"></i><i class="ken"></i><i class="ken short"></i><i class="you short"></i><i class="ken"></i></div>`)}
        ${chat && !timeline.length && !busy && html`<div class="chat-empty">
          ${pid === 'home' ? html`<img src="/ken.svg" width="46" height="46" alt=""/>
            <p>What can Ken take off your plate?</p>
            <div class="chat-examples">${examples.map((t) => html`<button class="btn sm" onClick=${() => { sent(); onSend(t, []).catch((e) => toast(e.message)); }}>${t}</button>`)}</div>`
          : html`<span class="empty-avatar" aria-hidden="true">${emoji || chat.name?.charAt(0).toUpperCase()}</span>
            <p>${chat.name}</p><span class="quiet-copy">Send a message to get started.</span>`}
        </div>`}
        ${timeline.map((item) => html`<div key=${item.key} data-key=${item.key}><${Safe} where="message">${item.el}<//></div>`)}
        ${!busy && failed && (last.action === 'credits' ? html`<${CreditChoices} onConnect=${onConnect} usage=${usage}/>` : html`<div class="msg-actions">${last.action === 'retry'
          ? html`<button class="btn sm" disabled=${retrying} onClick=${retry}>${retrying ? 'Trying again…' : 'Try again'}</button>`
          : html`<button class="btn sm" onClick=${onAIAccounts}>${last.action === 'connect' ? 'Connect your Claude or ChatGPT' : `Reconnect ${last.brain === 'codex' ? 'ChatGPT' : 'Claude'}`}</button>`}</div>`)}
        ${busy && (stream || activity || messages[messages.length - 1]?.role !== 'ken') ? html`<${Safe} where="live reply"><${Live} stream=${stream} activity=${pid !== 'home' && !messages.length ? 'Setting up…' : activity} onStop=${stop}/><//>`
          : chat && messages.length > 0 && html`<div class="typing idle" aria-hidden="true"><span class="pulse"></span><span class="ellipsis">\u00a0</span></div>`}
      </div>
    </div>
    <div class="chat-bottom">
      ${below && html`<button class="new-below" onClick=${toEnd}>↓ New reply</button>`}
      ${voiceSetup?.state === 'downloading' && html`<div class="voice-setup" role="status">Getting voice ready${voiceSetup.progress != null ? ` · ${Math.round(voiceSetup.progress * 100)}%` : '…'}</div>`}
      ${choices && html`<div class="model-choices">${choices.map(c=>html`<button class="btn sm" onClick=${()=>onChoice(c.text)}>${c.label}</button>`)}</div>`}
      <${Safe} where="message box"><${Composer} placeholder=${pid === 'home' ? `Tell ${chat?.name || 'Ken'} what you need…` : `Message ${projects.find((p) => p.id === pid)?.name || 'this agent'}…`} draft=${draft} onDraftUsed=${onDraftUsed} selection=${selection} clearSelection=${() => setSelection(null)} storageKey=${pid} dropped=${dropped} voice=${voice} toast=${toast} busy=${busy}
        onVoice=${(...args)=>{sent();onVoice(...args);}} onAttach=${(list, onProgress) => upload(pid, list, true, onProgress)} onStop=${stop}
        onSend=${async (text, files, library) => { sent(); await onSend(text, files, undefined, undefined, library); }} onTalk=${onTalk} libraryOn=${libraryOn}/><//>
    </div>
    ${dragging && html`<div class="dropzone">Drop files into your message</div>`}
  </section>`;
}

// ------------------------------------------------------------------ voice mode (hosted)

// Talk with Ken out loud, back and forth. The site Ken is hosted on runs a fast voice service that does the talking:
// /voice/start gives each call a one-use link and what Ken knows about them (GET /api/voice/context), and the talker
// hands real work to Ken here (ask_ken → /api/voice/ask, remember → /api/voice/remember). The voice service's key
// stays on the site; its client and audio worklets are served by Ken (vendor/elevenlabs/README.md).
let voiceClient = null;
function loadVoiceClient() {
  voiceClient ||= new Promise((resolve, reject) => {
    const tag = Object.assign(document.createElement('script'), { src: '/vendor/elevenlabs/client.js' });
    tag.onload = () => (window.ElevenLabsClient ? resolve(window.ElevenLabsClient) : reject(new Error('Voice mode didn’t load. Try again.')));
    tag.onerror = () => { voiceClient = null; tag.remove(); reject(new Error('Voice mode didn’t load. Check your connection and try again.')); };
    document.head.append(tag);
  });
  return voiceClient;
}
const VOICE_FILES = {
  workletPaths: { rawAudioProcessor: '/vendor/elevenlabs/rawAudioProcessor.js', audioConcatProcessor: '/vendor/elevenlabs/audioConcatProcessor.js' },
  libsampleratePath: '/vendor/elevenlabs/libsamplerate.worklet.js',
};
const TALK_CONNECT_WAIT = 25000;  // the whole way to a live call: the mic, Ken's context, the voice service
const TALK_LINES = { mic: 'Allow the microphone…', connecting: 'Connecting…', listening: 'Listening', speaking: 'Ken is talking', working: 'Ken is on it…', ended: 'Call ended', failed: '' };

async function voiceStatus() {
  try {
    const r = await fetch('/voice/status', { signal: AbortSignal.timeout(10000) });
    return r.ok && (r.headers.get('content-type') || '').includes('json') ? await r.json() : null;
  } catch { return null; }
}

function VoiceMode({ onClose }) {
  const [state, setState] = useState('mic');  // mic | connecting | live | ended | failed
  const [mode, setMode] = useState('listening');
  const [working, setWorking] = useState(0);
  const [muted, setMuted] = useState(false);
  const [problem, setProblem] = useState({ text: '', retry: true });
  const [seconds, setSeconds] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const session = useRef(null), call = useRef(null), lines = useRef([]), started = useRef(0), face = useRef(null), endButton = useRef(null);

  // Once per call: tell the site it ended (it counts the minutes from the voice service's own record), and put what
  // was said into the chat.
  const wrapUp = () => {
    const c = call.current;
    if (!c || c.done) return;
    c.done = true;
    const secs = started.current ? (Date.now() - started.current) / 1000 : 0;
    api('/voice/end', { json: { conversation_id: c.conversation_id } }).catch(() => {});
    if (lines.current.length) api('/api/voice/done', { json: { lines: lines.current, seconds: secs } }).catch(() => {});
  };
  const hangUp = () => { const s = session.current; session.current = null; s?.endSession?.().catch?.(() => {}); wrapUp(); };

  useEffect(() => {
    let gone = false, timer = 0;
    const fail = (text, retry = true) => {
      if (gone) return;
      clearTimeout(timer); hangUp();
      setProblem({ text, retry }); setState('failed');
    };
    started.current = 0; call.current = null; lines.current = [];
    setState('mic'); setProblem({ text: '', retry: true }); setSeconds(0); setMuted(false); setMode('listening');
    (async () => {
      // The microphone first, asked only now that they tapped: a refusal gets a plain answer.
      try {
        const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
        mic.getTracks().forEach((t) => t.stop());
      } catch (e) {
        return fail(e && e.name === 'NotAllowedError'
          ? 'Ken can’t hear you: this site isn’t allowed to use your microphone. Allow it in your browser’s settings for this site, then try again.'
          : 'No microphone was found. Check that one is connected, then try again.');
      }
      if (gone) return;
      setState('connecting');
      timer = setTimeout(() => fail('Couldn’t connect. Check your connection and try again.'), TALK_CONNECT_WAIT);
      let Client, start;
      try {
        [Client, start] = await Promise.all([loadVoiceClient(), api('/voice/start', { json: {}, timeout: TALK_CONNECT_WAIT })]);
      } catch (e) {
        return fail(e.message, !/minutes of voice mode/.test(e.message));
      }
      if (gone) return;
      call.current = start;
      try {
        const s = await Client.Conversation.startSession({
          signedUrl: start.signed_url, connectionType: 'websocket', dynamicVariables: start.dynamic_variables, ...VOICE_FILES,
          clientTools: {
            ask_ken: async ({ request }) => {
              setWorking((n) => n + 1);
              try { return (await api('/api/voice/ask', { json: { request }, timeout: 28000 })).answer; }
              catch { return 'Ken couldn’t be reached just now. Say so, and that it’s worth trying again in a moment.'; }
              finally { setWorking((n) => n - 1); }
            },
            remember: ({ fact }) => api('/api/voice/remember', { json: { fact } }).then(() => 'Saved.', () => 'That couldn’t be saved just now.'),
          },
          onConnect: () => { clearTimeout(timer); started.current = Date.now(); if (!gone) setState('live'); },
          onModeChange: ({ mode }) => !gone && setMode(mode),
          onMessage: ({ message, role, source }) => { if (message) lines.current.push({ role: (role || source) === 'user' ? 'you' : 'ken', text: message }); },
          onDisconnect: (d) => {
            if (gone || !session.current) return;
            if (d && d.reason === 'error') return fail('The call dropped. Try again.');
            session.current = null; wrapUp(); setState('ended');
          },
          onError: (message) => console.error('voice mode:', message),
        });
        if (gone) { s.endSession(); return; }
        session.current = s;
      } catch {
        fail('Couldn’t connect. Check your connection and try again.');
      }
    })();
    return () => { gone = true; clearTimeout(timer); hangUp(); };
  }, [attempt]);

  // The call's clock, and its end: the month's minutes running out ends it here (a call is 15 minutes at most; the
  // voice service ends it there itself).
  useEffect(() => {
    if (state !== 'live') return;
    const tick = setInterval(() => {
      lastTouch = Date.now();  // talking to Ken is using it, hands-free or not
      const secs = (Date.now() - started.current) / 1000;
      setSeconds(secs);
      const max = call.current?.max_seconds || 900;
      if (secs >= max + (max >= 900 ? 5 : 0)) {
        hangUp();
        if (max < 900) { setProblem({ text: `That’s all of this month’s voice minutes. They start again on ${call.current.resets_on}. You can still type to Ken.`, retry: false }); setState('failed'); }
        else setState('ended');
      }
    }, 500);
    return () => clearInterval(tick);
  }, [state]);

  // Ken's face moves with the voices: bigger as Ken speaks, a soft ring as they do.
  useEffect(() => {
    if (state !== 'live') return;
    let frame = 0;
    const draw = () => {
      const s = session.current;
      if (s && face.current) {
        face.current.style.setProperty('--out', Math.min(1, (s.getOutputVolume?.() || 0) * 2).toFixed(3));
        face.current.style.setProperty('--in', Math.min(1, (s.getInputVolume?.() || 0) * 3).toFixed(3));
      }
      frame = requestAnimationFrame(draw);
    };
    draw();
    return () => cancelAnimationFrame(frame);
  }, [state]);

  useEffect(() => {
    endButton.current?.focus();
    const key = (e) => { if (e.key === 'Escape') { hangUp(); onClose(); } };
    addEventListener('keydown', key);
    return () => removeEventListener('keydown', key);
  }, []);

  const mute = () => { const next = !muted; session.current?.setMicMuted(next); setMuted(next); };
  const line = state === 'live' ? (working ? TALK_LINES.working : muted ? 'Muted' : TALK_LINES[mode] || '') : TALK_LINES[state];
  const over = state === 'failed' || state === 'ended';
  return html`<div class=${'talk ' + state + ' ' + (state === 'live' ? mode : '') + (working ? ' working' : '')} role="dialog" aria-modal="true" aria-label="Voice call with Ken">
    <div class="talk-face" ref=${face}><img src="/ken.svg" alt=""/></div>
    <p class="talk-line" role="status">${line}</p>
    ${state === 'live' && html`<p class="talk-time">${durationLabel(seconds)}</p>`}
    ${problem.text && html`<p class="talk-problem" role="alert">${problem.text}</p>`}
    ${state === 'ended' && html`<p class="talk-note">What you said is in the chat.</p>`}
    <div class="talk-controls">
      ${state === 'live' && html`<button class=${'talk-mute' + (muted ? ' on' : '')} aria-pressed=${muted} onClick=${mute}>${muted ? 'Unmute' : 'Mute'}</button>`}
      ${state === 'failed' && problem.retry && html`<button class="talk-retry" onClick=${() => setAttempt((n) => n + 1)}>Try again</button>`}
      <button class="talk-end" ref=${endButton} onClick=${() => { hangUp(); onClose(); }}>${over ? 'Close' : 'End'}</button>
    </div>
  </div>`;
}

// claude-sonnet-4-5-20250929 → Sonnet 4.5
const modelName = (id) => { if (!id.startsWith('claude-')) return id; const [family, ...version] = id.replace(/^claude-/, '').replace(/-\d{8}$/, '').split('-'); return family[0].toUpperCase() + family.slice(1) + (version.length ? ' ' + version.join('.') : ''); };

function ModelPicker({ model, catalog, disabled, onChange }) {
  // A plan with Ken AI credits (model.ais): the menu says which AI the chat is on (their own Claude or ChatGPT, or Ken AI
  // credits) and switches between them. On credits Ken picks the model itself, so their own Claude shows no model list
  // there. A Ken that doesn't say yet (older): no menu on credits, as before.
  const ais = model.ais || [];
  if (model.credits && !ais.length) return null;
  const CREDITS = JSON.stringify(['credits', '']);
  // While Claude chats run on credits (also seen from a ChatGPT chat), picking their own Claude means leaving credits.
  const claudeOnCredits = model.credits || model.credits_on;
  const pick = (e) => {
    const [backend, id] = JSON.parse(e.target.value);
    if (backend === 'credits') onChange({ ai: 'credits' });
    else if (claudeOnCredits && backend === 'claude') onChange({ ai: 'claude' });
    else onChange({ backend, model: id });
  };
  const select = html`<select class="model-select" aria-label="AI and model" title=${model.warn || 'The AI this chat runs on'} disabled=${disabled} value=${model.credits ? CREDITS : JSON.stringify([model.backend, model.current || ''])} onChange=${pick}>
    ${(ais.length ? ais.filter((a) => a !== 'credits') : model.providers).map((backend) => {
      const label = backend === 'codex' ? (ais.length ? 'ChatGPT' : 'Codex') : 'Claude';
      const active = !model.credits && backend === model.backend;
      const listed = active ? model.choices : claudeOnCredits && backend === 'claude' ? [] : catalog[backend] || [];
      const choices = [...new Set([...listed, ...(active && model.current ? [model.current] : [])])];
      return html`<optgroup label=${ais.length ? `Your ${label}` : label}><option value=${JSON.stringify([backend, ''])}>${label} · Default</option>${choices.map((id) => html`<option value=${JSON.stringify([backend, id])}>${modelName(id)}</option>`)}</optgroup>`;
    })}
    ${ais.includes('credits') && html`<optgroup label="Ken AI credits"><option value=${CREDITS}>Ken AI credits${model.credits && model.until ? ` · until ${model.until}` : ''}</option></optgroup>`}
  </select>`;
  if (!model.warn) return select;
  const openPlan = (e) => {
    if (e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    openSettings('plan');
  };
  return html`<span class="ai-pick">${select}<a class="ai-warn" href="#/settings/plan" onClick=${openPlan} title=${model.warn} aria-label=${model.warn + ' Open Settings'}></a></span>`;
}

// What's wrong with the AI a chat runs on, for the dot on the top bar's AI menu: Ken's own word (their Claude or
// ChatGPT near or at a limit), else Ken AI credits running low or used up (from the site's usage).
const withWarning = (model, usage) => {
  if (!model || model.warn) return model;
  const credits = model.credits && (usage?.lines || []).find((l) => l.label === 'Ken AI credits');
  const warn = !credits ? '' : /^\$0(\.00)?$/.test(credits.left) && !usage.added ? 'Ken AI credits are used up.' : credits.low ? 'Ken AI credits are running low.' : '';
  return warn ? { ...model, warn } : model;
};

// Ken on the phone, from Ken's chat header: "Use on phone" until they have the app or Telegram, then gone (Settings →
// Phone manages it). linked: true / false, or null while unknown (then it isn't shown). Not on a phone-size screen.
function PhoneButton({ linked, onOpen }) {
  if (linked !== false) return null;
  return html`<button class="clear-button phone-cta wide-only" title="Talk to Ken from the Ken app or Telegram" onClick=${onOpen}>
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="6.5" y="2.75" width="11" height="18.5" rx="2.6"/><path d="M10.5 5.75h3"/><circle cx="12" cy="18" r=".6"/></svg>Use on phone</button>`;
}

function ChatHeader({ onClear, clearing, model, catalog, onRuntime, changingBrain, status, onRetry, awake, onAwake, connected, title, brain, onSettings, onReport, onProjectMenu, jobs = [], onJobs, phone, onPhone, pid = 'home', homeName, sideHidden, onSide }) {
  return html`<header class="chat-top">
    ${onSide && html`<${SideToggle} hidden=${sideHidden} onToggle=${onSide}/>`}
    ${title && html`<a class="chat-back" href=${brain ? chatHref(pid) : '#/chats'} aria-label=${brain ? 'Back to the chat' : 'Agents'}><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 5-7 7 7 7"/></svg></a>`}
    ${title && !brain && html`<a class="clear-button wide-only" href="#/chats">‹ Agents</a>`}
    <a class=${'chat-title' + (title ? '' : ' narrow-only')} href=${chatHref(pid, !brain)} title=${brain ? 'Back to the chat' : 'Open its Brain'}><i class="chat-dot" style=${{ background: title?.color || 'var(--ink)' }}></i><b>${title ? title.name : homeName || 'Ken'}</b>${brain && html`<small class="narrow-only">Brain</small>`}</a>
    ${brain && html`<a class="clear-button wide-only" href=${chatHref(pid)}>‹ Back to chat</a>`}
    ${status && html`<span class="ken-status" role="status"><i></i>${status}${onRetry && html` · <button class="text-action" onClick=${onRetry}>Try again</button>`}</span>`}
    <div class="chat-tools">${!brain && !title && phone !== null && phone !== undefined && html`<${PhoneButton} linked=${phone} onOpen=${onPhone}/>`}
      ${!brain && html`<span class="chat-tools wide-only">${title && html`<a class="clear-button chat-brain" href=${chatHref(pid, true)} title="Its goal, memory and files">Brain</a>`}${model && html`<${ModelPicker} model=${model} catalog=${catalog} disabled=${changingBrain} onChange=${onRuntime}/>`}${connected && html`<button class="clear-button" disabled=${clearing} title="Start a fresh conversation; keep memory and files" onClick=${onClear}>Clear</button>`}</span>`}
      ${!brain && model?.ais?.length > 0 && html`<span class="narrow-only top-ai"><${ModelPicker} model=${model} catalog=${catalog} disabled=${changingBrain} onChange=${onRuntime}/></span>`}
      <${ChatMenu} pid=${pid} brain=${brain} model=${model} catalog=${catalog} onRuntime=${onRuntime} changingBrain=${changingBrain} connected=${connected} onClear=${onClear} clearing=${clearing} onSettings=${onSettings} onPick=${title ? onProjectMenu : null}/><button class="clear-button wide-only" onClick=${onSettings}>Settings</button></div>
  </header>`;
}

// Connect Claude or ChatGPT with their own subscription: the same screen in the Mac app and in the browser.
function Connect(props) {
  return html`<${LocalConnect} ...${props}/>`;
}

function LocalConnect({ onDone, backend = 'claude', start = false, tab = null, onBack }) {
  const isCodex = backend === 'codex', label = isCodex ? 'ChatGPT' : 'Claude';
  const [step, setStep] = useState('start'), [url, setUrl] = useState(''), [device, setDevice] = useState(''), [value, setValue] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  // In the Mac app the browser is on this computer, so the sign-in finishes by itself and a code is rarely needed.
  const [codeOpen, setCodeOpen] = useState(!window.kenDesktop);
  // In a browser (Ken in the cloud) the sign-in page opens in a tab made straight from the click, the only way a
  // browser allows; the Mac app's own browser opens by itself.
  const [pct, setPct] = useState(null);
  useEffect(() => {  // the first connect may download Claude Code or Codex
    if (!busy) { setPct(null); return; }
    const t = setInterval(() => api('/api/setup').then((r) => setPct(r.runtimes?.[backend]?.progress ?? null)).catch(() => {}), 1000);
    return () => clearInterval(t);
  }, [busy]);
  const go = async (body, tab = null) => {
    setBusy(true); setError('');
    try { const r = await api('/api/setup', { json: { ...body, backend }, timeout: 600000 }); if (r.url) { setUrl((window.kenDesktop && r.browser_url) || r.url); setDevice(r.code || ''); setValue(''); setStep('code'); if (tab) tab.location.href = r.url; else if (isCodex) window.open(r.url, '_blank', 'noopener'); } else tab?.close(); const account = r.providers?.[backend] || r; if (r.error || account.error) setError(r.error || account.error); if (account.connected && account.how !== 'included') onDone(r); }
    catch (e) { tab?.close(); setError(e.message); } finally { setBusy(false); }
  };
  const begin = () => go({ action: 'start' }, window.kenDesktop ? null : window.open('', '_blank'));
  useEffect(() => { if (start) go({ action: 'start' }, tab); }, []);
  // Approving in the browser usually connects Ken by itself, with no code to paste.
  useEffect(() => {
    if (step !== 'code') return;
    const timer = setInterval(async () => { try { const r = await api('/api/setup'), account = r.providers?.[backend] || r; if (r.error || account.error) setError(r.error || account.error); if (account.connected && account.how !== 'included') { clearInterval(timer); onDone(r); } } catch {} }, 2000);
    // A sign-in left open stops being watched after 15 minutes, and says so.
    const limit = setTimeout(() => { clearInterval(timer); setError('This sign-in timed out. Start again when you’re ready.'); }, 900000);
    return () => { clearInterval(timer); clearTimeout(limit); };
  }, [step]);
  const field = (placeholder) => html`<input class="connect-input" autofocus placeholder=${placeholder} value=${value} onInput=${(e) => setValue(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && value.trim() && !busy && go({ code: value })}/>`;
  return html`<div class="connect"><img src="/ken.svg" alt=""/><h1>Connect ${label}</h1>
    ${step === 'start' && html`<p>Sign in with your ${label} account. Ken uses your plan, so there’s nothing else to pay.</p>
      <button class="btn primary" disabled=${busy} onClick=${begin}>${busy ? `Getting ${label} ready…${pct ? ` ${Math.round(pct * 100)}%` : ''}` : `Connect ${label}`}</button>`}
    ${step === 'code' && html`<p>Finish signing in in your browser. Ken connects by itself.</p>
      ${device && html`<p>Type this code on that page:</p><p class="connect-device-code">${device}</p>`}
      <a class="text-action" href=${url} target="_blank" rel="noopener">Page didn’t open? Open the sign-in page</a>
      ${error ? html`<button class="btn primary" disabled=${busy} onClick=${begin}>Try again</button>`
        : !isCodex && (codeOpen ? html`<p class="connect-code-note">If Claude shows you a code instead, paste it here.</p>${field('Paste the code')}
      <button class="btn primary" disabled=${busy || !value.trim()} onClick=${() => go({ code: value })}>${busy ? 'Connecting…' : 'Connect'}</button>`
        : html`<button class="text-action" onClick=${() => setCodeOpen(true)}>Claude gave you a code?</button>`)}
      ${!onBack && !error && html`<button class="text-action" disabled=${busy} onClick=${begin}>Start over</button>`}`}
    ${onBack && html`<button class="text-action" disabled=${busy} onClick=${onBack}>Back</button>`}
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
  </div>`;
}

// Ken on a computer in the cloud: there's no browser on that computer, so every way in works from wherever you are.
// Claude: sign in and paste the code Claude shows, paste a token from `claude setup-token`, or an API key.
// ChatGPT: open a page, type the code shown here; or an API key.

// First run, nothing connected yet: Ken runs on a Claude or a ChatGPT account. The other can be added later in Settings.
function FirstConnect({ onPick, onDone }) {
  const [backend, setBackend] = useState(''), tab = useRef(null);
  // In a browser, the sign-in tab has to be opened by the click itself; Connect points it at Claude or OpenAI.
  const pick = (b) => { tab.current = window.kenDesktop ? null : window.open('', '_blank'); setBackend(b); onPick(b); };
  if (backend) return html`<${Connect} key=${backend} backend=${backend} start tab=${tab.current} onDone=${onDone} onBack=${() => setBackend('')}/>`;
  return html`<div class="connect first-connect"><img src="/ken.svg" alt=""/><h1>Connect Ken</h1>
    <p>Ken runs on your Claude or ChatGPT subscription. Sign in once and you’re set.</p>
    <button class="btn primary" onClick=${() => pick('claude')}>Connect Claude</button>
    <button class="btn primary" onClick=${() => pick('codex')}>Connect ChatGPT</button>
    <p class="first-connect-note">You can add the other one later in Settings.</p></div>`;
}

// A brand-new Ken in the cloud, before its first words: how should it think? Their own Claude or ChatGPT (the same
// Connect as above), or Ken AI credits (free to try, or the plan's). Asked once (setup.json "ai"); Settings → AI later.
function FirstThink({ usage, onPick, onConnected, onCredits }) {
  const [backend, setBackend] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState(''), tab = useRef(null);
  const pick = (b) => { tab.current = window.open('', '_blank'); setBackend(b); onPick(b); };
  const credits = async () => {
    setBusy(true); setError('');
    try { onCredits(await api('/api/setup', { json: { action: 'ai', ai: 'credits' } })); } catch (e) { setError(e.message); setBusy(false); }
  };
  if (backend) return html`<${Connect} key=${backend} backend=${backend} start tab=${tab.current} onBack=${() => setBackend('')}
    onDone=${(r) => api('/api/setup', { json: { action: 'ai', ai: backend } }).catch(() => r).then(onConnected)}/>`;
  const free = !usage || usage.free;
  const option = (label, sub, onClick, primary) => html`<button class=${'think-option' + (primary ? ' primary' : '')} disabled=${busy} onClick=${onClick}><b>${label}</b><span>${sub}</span></button>`;
  // Ken AI credits first, sold as complete (nothing else to buy); their own plan is the quiet alternative below.
  const none = usage?.credits_left && !(parseFloat(usage.credits_left.replace(/[^0-9.]/g, '')) > 0);
  const left = (usage?.credits_left || '$1').replace(/\.00$/, '');
  return html`<div class="connect first-connect first-think"><img src="/ken.svg" alt=""/><h1>How should Ken think?</h1>
    <div class="think-options" role="group" aria-label="How Ken thinks">
      ${none
        // None left (a used-up trial or month): a paid plan can add more; their own plan below still works.
        ? usage.topup_url && html`<a class="think-option primary" href=${usage.topup_url}><b>Add Ken AI credits</b><span>None left this month. Add any amount, or use your own plan below.</span></a>`
        : option(busy ? 'Starting…' : 'Use Ken AI credits',
          free ? `Everything Ken does, ready now. ${left} free to start, nothing else to buy.`
               : `Everything Ken does, included in your plan. Nothing else to buy.`, credits, true)}
      <p class="think-or">Already pay for Claude or ChatGPT? Ken can use it instead.</p>
      ${option('Connect Claude', 'Use your Claude plan', () => pick('claude'))}
      ${option('Connect ChatGPT', 'Use your ChatGPT plan', () => pick('codex'))}
    </div>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    <p class="first-connect-note">You can switch any time in Settings → AI.</p></div>`;
}


// What Ken can use, connected right here: browser, email, calendar, plus any tool Ken adds itself.
// A connected tool has a switch (does Ken use it); one that isn't connected has Connect.
// Connect any inbox over IMAP with its password. Ken finds who runs the email they typed (from the address, or a
// business domain's mail records) and shows the steps to make the password it signs in with. onDone gets the new
// connections (/api/connections).
// Apple Calendar: an app-specific password from their Apple Account, checked with Apple before it's kept (Ken's own
// connection, like IMAP: Apple has no sign-in for apps). The steps and the link come from Ken (connections.py).
function AppleCalendarForm({ info, onDone, onCancel }) {
  const [appleId, setAppleId] = useState(''), [password, setPassword] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const ready = /@/.test(appleId) && password.trim() && !busy;
  const box = useRef(null);  // opened from the bottom of a long list: the form comes into view, ready to type
  useEffect(() => { box.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); box.current?.querySelector('input')?.focus({ preventScroll: true }); }, []);
  const connect = async () => {
    setBusy(true); setError('');
    try { const r = await api('/api/connections/apple-calendar', { json: { apple_id: appleId.trim(), password: password.trim() }, timeout: 60000 }); setPassword(''); onDone(r); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  return html`<div class="conn-form" ref=${box}>
    <div class="conn-walk"><p class="conn-steps">Apple Calendar needs an app password for Ken, not your Apple Account password:</p>
      <ol class="conn-steps">${(info?.steps || []).map((step) => html`<li>${step}</li>`)}</ol>
      ${info?.link && html`<a class="btn sm" href=${info.link} target="_blank" rel="noopener">Open your Apple Account ↗</a>`}</div>
    <input class="np-input" type="email" autocomplete="email" placeholder="Apple Account email" value=${appleId} onInput=${(e) => setAppleId(e.target.value)}/>
    <input class="np-input" type="password" autocomplete="off" placeholder="Paste the app password" value=${password} onInput=${(e) => setPassword(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && ready && connect()}/>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    <div class="row np-actions"><button class="btn ghost" onClick=${onCancel}>Cancel</button><button class="btn primary" disabled=${!ready} onClick=${connect}>${busy ? 'Checking…' : 'Connect'}</button></div>
  </div>`;
}

function EmailForm({ onDone, onCancel }) {
  const [address, setAddress] = useState(''), [password, setPassword] = useState(''), [server, setServer] = useState('');
  const [provider, setProvider] = useState(null), [busy, setBusy] = useState(false), [error, setError] = useState('');
  useEffect(() => {
    setProvider(null);
    if (!/^[^@\s]+@[^@\s]+\.[a-z]{2,}$/i.test(address.trim())) return;
    let alive = true;
    const t = setTimeout(() => api('/api/connections/email-provider', { json: { address: address.trim() } }).then((r) => alive && setProvider(r)).catch(() => alive && setProvider({})), 400);
    return () => { alive = false; clearTimeout(t); };
  }, [address]);
  const ready = provider && !provider.blocked && address && password && !busy;
  const connect = async () => {
    setBusy(true); setError('');
    try { const r = await api('/api/connections/email', { json: { address, password, imap_host: server.trim() } }); setPassword(''); onDone(r); }
    catch (e) { setError(e.message); if (/server/.test(e.message)) setServer(server || ' '); }
    finally { setBusy(false); }
  };
  return html`<div class="conn-form">
    <input class="np-input" autofocus type="email" autocomplete="email" placeholder="Email address" value=${address} onInput=${(e) => setAddress(e.target.value)}/>
    ${!provider ? html`<p class="conn-steps">Type your email first. Ken then shows you which password to use and how to get it.</p>`
    : provider.blocked ? html`<p class="conn-steps">${provider.blocked}</p>` : html`
      ${provider.steps ? html`<div class="conn-walk"><p class="conn-steps">${provider.app_password ? `${provider.name} needs an app password for Ken, not your normal one:` : `${provider.name}:`}</p>
        <ol class="conn-steps">${provider.steps.map((step) => html`<li>${step}</li>`)}</ol>
        ${provider.link && html`<a class="btn sm" href=${provider.link} target="_blank" rel="noopener">${provider.link_label} ↗</a>`}</div>`
      : html`<p class="conn-steps">Use your ${provider.name ? provider.name + ' ' : ''}email password, the one you sign in to your email with.</p>`}
      <input class="np-input" type="password" autocomplete="off" placeholder=${provider.app_password ? 'Paste the app password' : 'Password'} value=${password} onInput=${(e) => setPassword(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && ready && connect()}/>
      ${server && html`<input class="np-input" placeholder="Mail server, e.g. imap.gmail.com" value=${server.trim()} onInput=${(e) => setServer(e.target.value)}/>`}`}
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    <div class="row np-actions"><button class="btn ghost" onClick=${onCancel}>Cancel</button>${provider && !provider.blocked && html`<button class="btn primary" disabled=${!ready} onClick=${connect}>${busy ? 'Checking…' : 'Connect'}</button>`}</div>
  </div>`;
}

function BrowserTool({ browser, refresh }) {
  const { id, choices, connected } = browser;
  const { name, page } = choices.find((b) => b.id === id) || {};
  const [open, setOpen] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const change = async (id, action) => {
    setBusy(true); setError('');
    try {
      refresh(await api('/api/connections/browser', { json: { id, action }, timeout: 60000 }));
      setOpen('');
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  const safari = id === 'safari';
  // A Mac app from before the picker only knows how to open Chrome's page: keep that working with a newer engine.
  const desktop = window.kenDesktop?.connectBrowser || (id === 'chrome' && window.kenDesktop?.connectChrome ? () => window.kenDesktop.connectChrome() : undefined);
  const waiting = !safari && (open === 'connect' && !connected || open === 'disconnect' && connected);
  useEffect(() => {
    if (!waiting || busy) return;
    let live = true;
    const t = setInterval(() => api('/api/connections').then((r) => { if (live) refresh(r); }).catch(() => {}), 1500);
    return () => { live = false; clearInterval(t); };
  }, [waiting, busy]);
  if (!choices.length) return html`<p class="conn-steps">No supported browser found on this computer. Install a supported browser, then reopen Tools.</p>`;
  const start = () => {
    if (safari && connected) return change(id, 'disconnect');
    setOpen(connected ? 'disconnect' : 'connect');
    desktop?.(id);
  };
  return html`<div class="browser-tool">
    ${browser.missing && html`<p class="conn-steps">Ken couldn’t find ${browser.missing} on this computer. Choose another browser or reinstall it.</p>`}
    <div class="conn-list"><div>
      <select class="np-input" aria-label="Browser Ken uses" value=${id} disabled=${busy} onChange=${(e) => {
        const next = e.target.value;
        e.target.value = id;
        change(next, 'select');
      }}>${!id && html`<option value="" disabled>Choose a browser</option>`}${choices.map((b) => html`<option value=${b.id}>${b.name}</option>`)}</select>
      ${connected && html`<span class="conn-on"><i></i>${safari ? 'Enabled' : 'Debugging detected'}</span>`}
      ${id && !waiting && !(safari && open && !connected) && html`<button class="text-action" disabled=${busy} onClick=${start}>${connected ? 'Disconnect' : 'Connect'}</button>`}
    </div></div>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    ${safari && html`<p class="conn-steps">Ken can open new Safari windows, read pages, click and fill forms. Screenshots aren’t available.</p>`}
    ${safari && open === 'connect' && !connected && html`<div class="conn-form">
      <ol class="conn-steps">
        <li>In Safari → Settings → Advanced, turn on <b>Show features for web developers</b>.</li>
        <li>In Settings → Developer, turn on <b>Allow JavaScript from Apple Events</b>. This lets apps with Safari automation access run scripts on web pages.</li>
        <li>Check access below and allow control of Safari if asked. Ken tests a blank window.</li>
      </ol>
      <div class="row np-actions"><button class="btn ghost" disabled=${busy} onClick=${() => { setOpen(''); setError(''); }}>Cancel</button>
        <button class="btn primary" disabled=${busy} onClick=${() => change(id, 'connect')}>${busy ? 'Checking…' : 'Check access'}</button></div>
    </div>`}
    ${waiting && html`<div class="conn-form">
      <p class="conn-steps">In ${name}, open <b>${page}</b> and switch ${connected ? 'off' : 'on'} <b>Allow remote debugging</b>.</p>
      ${!connected && html`<p class="conn-steps">${id === 'chrome' ? 'Needs Chrome 144 or newer.' : 'If this switch is missing, update your browser or choose another one.'} Waiting for ${name}…</p>`}
      <div class="row np-actions"><button class="btn ghost" onClick=${() => setOpen('')}>Cancel</button>
        ${desktop && html`<button class="btn ghost" onClick=${() => desktop(id)}>Open ${name} again</button>`}</div>
    </div>`}
    ${!safari && connected && open === 'connect' && html`<p class="conn-steps">When ${name} asks, click <b>Allow</b> to let Ken use your browser.</p>`}
  </div>`;
}

function ToolList({ tools, onUse, onAddTool, switches = true }) {
  const [state, setState] = useState(null), [open, setOpen] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [url, setUrl] = useState(''), [want, setWant] = useState('');
  useEffect(() => { api('/api/connections').then(setState).catch((e) => setError(e.message)); }, []);
  const act = async (path, opts, after) => {
    setBusy(true); setError('');
    try { setState(await api(path, opts)); setOpen(''); after?.(); } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  if (!state) return html`<p class="np-note">${error || 'Loading…'}</p>`;
  if (!Array.isArray(state.emails) || !Array.isArray(state.calendars)) return html`<p class="np-note">Connections are unavailable on this computer.</p>`;
  const row = (icon, title, text, right, body) => html`<div class="conn"><div class="conn-row"><span class="conn-icon">${icon}</span><div class="conn-text"><b>${title}</b><span>${text}</span></div><div class="conn-right">${right}</div></div>${body}</div>`;
  const on = (label) => html`<span class="conn-on"><i></i>${label}</span>`;
  const icon = (d) => html`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d=${d}/></svg>`;
  const use = (t, connected, connect) => connected
    ? switches && html`<input class="job-switch" type="checkbox" role="switch" aria-label=${`Ken uses ${TOOL_NAMES[t]}`} title="Ken uses it" checked=${tools.use.includes(t)} onChange=${(e) => onUse(t, e.target.checked)}/>`
    : connect;
  const emailRow = row(icon('M4 6h16v12H4zM4 7l8 6 8-6'), 'Email', 'Search, read and draft replies. Sends only when you say so.',
      use('email', state.emails.length > 0, open !== 'email' && html`<button class="text-action" onClick=${() => { setOpen('email'); setError(''); }}>Connect</button>`),
      html`${state.emails.length > 0 && html`<div class="conn-list">${state.emails.map((e) => html`<div>${on(e.address)}<button class="text-action" disabled=${busy} onClick=${() => act(`/api/connections/email?address=${encodeURIComponent(e.address)}`, { method: 'DELETE' })}>Disconnect</button></div>`)}${open !== 'email' && html`<div><button class="text-action" onClick=${() => { setOpen('email'); setError(''); }}>Add another</button></div>`}</div>`}
      ${open === 'email' && html`<${EmailForm} onDone=${(r) => { setState(r); setOpen(''); }} onCancel=${() => setOpen('')}/>`}`);
  const globe = icon('M21 12a9 9 0 11-18 0 9 9 0 0118 0zM3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18');
  return html`<div class="tool-list">
    ${HOSTED ? row(globe, 'Browser', HOSTED_BROWSER ? 'Ken’s own browser on its computer: opens websites, reads them and fills in forms.' : 'Ken’s own browser isn’t part of your plan.',
      HOSTED_BROWSER ? use('browser', true, null) || on('On') : null)
    : row(globe, 'Browser', 'Choose the signed-in browser Ken uses for websites and forms.',
      use('browser', state.browser?.connected, null),
      state.browser && html`<${BrowserTool} key=${state.browser.id} browser=${state.browser} refresh=${setState}/>`)}
    ${emailRow}
    ${row(icon('M4 6h16v14H4zM4 10h16M9 3v4M15 3v4'), 'Calendar', 'Ken reads your schedule for briefs and planning. Read-only.',
      use('calendar', state.calendars.length > 0, open !== 'calendar' && html`<button class="text-action" onClick=${() => { setOpen('calendar'); setError(''); }}>Connect</button>`),
      html`${state.calendars.length > 0 && html`<div class="conn-list">${state.calendars.map((c, i) => html`<div>${on(c.name)}<button class="text-action" disabled=${busy} onClick=${() => act(`/api/connections/calendar?index=${i}`, { method: 'DELETE' })}>Remove</button></div>`)}${open !== 'calendar' && html`<div><button class="text-action" onClick=${() => { setOpen('calendar'); setError(''); }}>Add another</button></div>`}</div>`}
      ${open !== 'apple' && state.apple_calendar && !state.apple_calendar.connected && html`<div class="conn-list"><div><span>Apple Calendar, so Ken can add events</span><button class="text-action" onClick=${() => { setOpen('apple'); setError(''); }}>Connect</button></div></div>`}
      ${open === 'apple' && html`<${AppleCalendarForm} info=${state.apple_calendar} onDone=${(r) => { setState(r); setOpen(''); }} onCancel=${() => setOpen('')}/>`}
      ${open === 'calendar' && html`<div class="conn-form">
        <input class="np-input" autofocus placeholder="https://calendar.google.com/calendar/ical/…/basic.ics" value=${url} onInput=${(e) => setUrl(e.target.value)}/>
        <p class="conn-steps">In Google Calendar: <b>Settings</b> → your calendar → <b>Integrate calendar</b> → copy <b>Secret address in iCal format</b>. Outlook has a similar private link.</p>
        <div class="row np-actions"><button class="btn ghost" onClick=${() => setOpen('')}>Cancel</button><button class="btn primary" disabled=${busy || !url.trim()} onClick=${() => act('/api/connections/calendar', { json: { url } }, () => setUrl(''))}>${busy ? 'Checking…' : 'Add calendar'}</button></div>
      </div>`}`)}    ${Object.keys(tools.mcp || {}).map((t) => row(icon('M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z'), t, 'Added by Ken.', on('On')))}
    ${open === 'add' ? html`<div class="conn-form tool-add"><input class="np-input" autofocus placeholder="Stripe, GitHub, Notion…" value=${want} onInput=${(e) => setWant(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && want.trim() && onAddTool(want.trim())}/>
        <p class="conn-steps">Ken sets it up in the chat: an MCP server, a command-line tool or an API, whichever works best, and asks for anything it needs.</p>
        <div class="row np-actions"><button class="btn ghost" onClick=${() => setOpen('')}>Cancel</button><button class="btn primary" disabled=${!want.trim()} onClick=${() => onAddTool(want.trim())}>Ask Ken</button></div></div>`
      : html`<button class="text-action tool-add-btn" onClick=${() => { setOpen('add'); setWant(''); }}>+ Add a tool</button>`}
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
  </div>`;
}

const BOT_TOKEN = /\d{6,}:[A-Za-z0-9_-]{30,}/;  // a BotFather code, alone or inside its whole message

// Ken on your phone, wherever it's set up (first run, Settings): make a bot with BotFather on the
// phone, then paste its code here. An iPhone's copy is already on this Mac's clipboard, and Ken
// picks it up by itself.
function PhoneSteps({ toast, onPaired }) {
  const [phone, setPhone] = useState(null);
  const [botToken, setBotToken] = useState(''), [found, setFound] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const waiting = phone && !phone.paired && !phone.connected;
  const [noHandoff, setNoHandoff] = useState(false);  // the QR couldn't be made: show the steps instead
  useEffect(() => { api('/api/phone').then(setPhone).catch((e) => setError(e.message)); }, []);
  // Send it from the phone (encrypted, through kencomputer.dev): a QR while they're on this step.
  useEffect(() => {
    if (!waiting || phone.handoff) return;
    api('/api/phone/handoff', { json: {} }).then((h) => setPhone((p) => ({ ...p, handoff: h }))).catch(() => setNoHandoff(true));
  }, [waiting, !!phone?.handoff]);  // and again after "No, it isn't"
  useEffect(() => () => { api('/api/phone/handoff', { method: 'DELETE' }).catch(() => {}); }, []);
  // Every 2s: has the phone sent the code, or tapped Start on the new bot?
  useEffect(() => {
    if (!phone || phone.paired) return;
    const timer = setInterval(() => api('/api/phone').then((p) => {
      setPhone(p);
      if (p.paired) { toast?.(`Ken is on your phone. Say hi to @${p.bot}.`); onPaired?.(); }
    }).catch(() => {}), 2000);
    return () => clearInterval(timer);
  }, [phone?.paired]);
  // Only a bot token is ever read from the clipboard, nothing else.
  const fromClipboard = async (asked) => {
    let code = null;
    try {
      code = window.kenDesktop?.botTokenFromClipboard ? await window.kenDesktop.botTokenFromClipboard()
        : asked ? ((await navigator.clipboard.readText()).match(BOT_TOKEN) || [])[0] : null;
    } catch {}
    if (code) { setBotToken(code); setFound(true); setError(''); }
    else if (asked) setError('Nothing to paste yet. Copy the code in Telegram first.');
  };
  useEffect(() => {
    if (!waiting) return;
    const look = () => { if (!document.hidden) fromClipboard(false); };
    look(); addEventListener('focus', look);
    return () => removeEventListener('focus', look);
  }, [waiting]);
  const act = async (opts) => {
    setBusy(true); setError('');
    try { setPhone(await api(opts.path || '/api/phone', opts)); setBotToken(''); } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  const on = (label) => html`<span class="conn-on"><i></i>${label}</span>`;
  if (!phone) return html`<p class="np-note">${error || 'Loading…'}</p>`;
  if (phone.paired) return html`<div class="conn-list phone-list"><div>${on(phone.owner ? `@${phone.bot} · ${phone.owner}` : '@' + phone.bot)}<button class="text-action" disabled=${busy} onClick=${() => act({ method: 'DELETE' })}>Disconnect</button></div></div>`;
  if (phone.handoff?.bot) return html`<div class="phone-confirm">
    <p class="phone-confirm-q">Is this the bot you just made?</p>
    <p class="phone-confirm-bot">@${phone.handoff.bot}</p>
    <button class="btn primary" disabled=${busy} onClick=${() => act({ json: {}, path: '/api/phone/handoff/confirm' })}>${busy ? 'Connecting…' : 'Connect'}</button>
    <button class="text-action" disabled=${busy} onClick=${() => act({ method: 'DELETE', path: '/api/phone/handoff' })}>Not mine</button></div>`;
  if (phone.connected) return html`<div class="phone-last-step"><p>Last step: on your phone, open <a class="text-action" href=${phone.link} target="_blank" rel="noopener">@${phone.bot}</a> and say hi.</p>
    <button class="text-action" disabled=${busy} onClick=${() => act({ method: 'DELETE' })}>Use a different bot</button></div>`;
  return html`<div class="phone-steps-box">
    ${!phone.handoff && !noHandoff ? html`<div class="phone-lead phone-lead-wait" aria-busy="true"></div><p class="phone-lead-note">Scan with your phone\u2019s camera. It walks you through making your Telegram bot, about 2 minutes.</p>`
    : phone.handoff?.qr ? html`<div class="phone-lead">
        <div class="phone-lead-qr" dangerouslySetInnerHTML=${{ __html: phone.handoff.qr }}></div>
        <video class="phone-video" src="/media/botfather.mp4" autoplay muted loop playsinline aria-label="What you'll do in Telegram"></video>
      </div>
      <p class=${'phone-lead-note' + (phone.handoff.error ? ' err' : '')}>${phone.handoff.error || 'Scan with your phone\u2019s camera. It walks you through making your Telegram bot, about 2 minutes.'}</p>`
    : html`<div class="phone-how">
      <video class="phone-video" src="/media/botfather.mp4" autoplay muted loop playsinline aria-label="What you'll do in Telegram"></video>
      <div>
        <ol class="phone-steps">
          <li>In Telegram, open <a class="text-action" href="https://t.me/BotFather" target="_blank" rel="noopener">@BotFather</a> and tap <b>Start</b></li>
          <li>Send <code>/newbot</code>, then a name, then a username ending in <code>bot</code></li>
          <li>Copy the long code it sends back and paste it below</li>
        </ol>
        <div class="phone-qr"><img src="/media/botfather-qr.svg" alt="QR code that opens @BotFather"/><span>Scan with your phone's camera to open @BotFather</span></div>
      </div>
    </div>`}
    <div class="token-row"><input class="np-input" aria-label="BotFather code" placeholder=${phone.handoff?.qr ? "Or paste the code here" : "Paste the BotFather code"} value=${botToken}
          onInput=${(e) => { const v = e.target.value, code = (v.match(BOT_TOKEN) || [])[0]; setBotToken(code || v); setFound(!!code && code !== v.trim()); }}/>
          <button class="btn" onClick=${() => fromClipboard(true)}>Paste</button>
          <button class="btn primary" disabled=${busy || !botToken.trim()} onClick=${() => act({ json: { token: botToken } })}>${busy ? 'Checking…' : 'Connect'}</button></div>
        ${(error || found) && html`<p class=${'token-hint' + (error ? ' err' : '')} role=${error ? 'alert' : 'status'}>${error || 'Found the code from BotFather'}</p>`}
  </div>`;
}

// First run, step 2 of 2 (after Connect Claude): the two ways to reach Ken, and the phone set up
// or skipped. Then the chat opens and Ken takes it from there.
// Ken in the cloud: Telegram is linked on the account page (the site keeps the bot); here it's just where to go.
// Hosted Ken: apps are connected on the host's Apps page; this shows which are, and links there.
// Hosted Ken's Settings → Apps: connected apps, search, and Connect, right here. The site serves Ken, so its
// /account/*.json answers on this same address. Connect goes to the app's own sign-in, which comes back here.

// Settings' own copy of the chat's apps bar: their apps need the move to the new system, or reconnecting (the site's
// /account/apps/status.json). Opens the Apps tab, where the card and the Reconnect list are.
function AppsNote({ onGo }) {
  const [note, setNote] = useState(null);
  useEffect(() => { fetch('/account/apps/status.json', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : null).then((s) => setNote(s && (s.upgrade || s.reconnect?.length) ? s : null)).catch(() => {}); }, []);
  if (!note) return null;
  return html`<div class="apps-bar" role="status">${note.upgrade ? 'Ken has moved to a new system for connecting your apps. Update once to keep them working: it takes a minute.' : `Reconnect ${note.reconnect.join(', ')} so Ken can use ${note.reconnect.length > 1 ? 'them' : 'it'} again.`}<button class="btn primary" onClick=${onGo}>${note.upgrade ? 'Update apps' : 'Reconnect'}</button></div>`;
}

// On their own computer, signed in to their Ken account (MacApps, `mac`): the same list from the same site, asked by
// this computer (/api/account/apps); an app's sign-in opens in their browser, and Ken looks until it's connected.
function HostedApps({ mac }) {
  const [data, setData] = useState(null), [error, setError] = useState(''), [q, setQ] = useState(''), [busy, setBusy] = useState('');
  const [waiting, setWaiting] = useState('');  // mac: the app whose sign-in is open in their browser
  const say = new URLSearchParams(location.search);
  // Two tabs: Find apps (search, the default) and Connected (everything they've connected). Back from an app's
  // sign-in, Connected opens, with the new app in it.
  const [tab, setTab] = useState(say.get('connected') ? 'connected' : 'find');
  // Each connected app's accounts, named by Ken's computer (it asks the apps themselves: /api/apps); the site's own
  // list (no names, its own ids) stands in when Ken can't be asked.
  // What was connected last time shows at once (remembered in this browser), and Ken's fresh answer replaces it quietly:
  // nothing waits or jumps. Never seen yet: the site's list, with the account names as placeholders until Ken says.
  const [mine, setMine] = useState(() => cached('apps-mine')), [asking, setAsking] = useState('');
  // Whatever goes wrong here (or right, back from an app's sign-in) is a toast: seen wherever they've scrolled to.
  const told = useRef(false);
  useEffect(() => { if (say.get('app_problem')) notify("That didn't connect. Try again."); }, []);
  useEffect(() => {
    if (told.current || !data || !say.get('connected')) return;
    told.current = true;
    notify(`${data.connected?.find((c) => c.slug === say.get('connected'))?.name || 'The app'} is connected ✓`);
  }, [data]);
  // IMAP: any inbox with its password, for technical users; Ken's computer holds these, not the app catalog.
  const [mail, setMail] = useState(() => cached('apps-mail')), [imap, setImap] = useState(false);
  const imapShown = !mac && (!q.trim() || /imap|mail|inbox|smtp/i.test(q));  // on their own computer these are in Settings → Tools
  // Apple Calendar: Ken's own connection too. Shown only when Ken says it can (an older Ken can't).
  const [local, setLocal] = useState(() => cached('apps-local')), [appleForm, setAppleForm] = useState(false);
  const appleInfo = mac ? null : local?.apple_calendar, appleShown = !!appleInfo && (!q.trim() || /apple|icloud|ical|calendar/i.test(q));
  const appleIndex = (local?.calendars || []).findIndex((c) => c.kind === 'apple');
  const gotConnections = (r) => { setMail(r.emails); keep('apps-mail', r.emails); setLocal(r); keep('apps-local', r); };
  const load = (query = q) => { setError(''); const ask = query ? '?q=' + encodeURIComponent(query) : '';
    (mac ? api('/api/account/apps' + ask) : fetch('/account/apps.json' + ask, { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : Promise.reject()))
      .then(setData).catch((e) => { setError("Couldn't load your apps just now."); if (mac && [401, 402, 409].includes(e?.status)) mac(); }); };
  const loadMine = (fresh) => api('/api/apps' + (fresh ? '?fresh=1' : ''), { timeout: 60000 }).then((r) => { setMine(r.connected); keep('apps-mine', r.connected); })
    .catch(() => setMine((m) => m || false));
  useEffect(() => { load(''); loadMine(!!(say.get('say') || say.get('connected'))); if (mac) setMail([]); else api('/api/connections').then(gotConnections).catch(() => setMail((m) => m || [])); }, []);
  // mac: back from the browser, or while an app's sign-in is open there, look again; say so once it's connected.
  useEffect(() => {
    if (!mac) return;
    const back = () => { if (!document.hidden) { load(); loadMine(true); } };
    window.addEventListener('focus', back);
    return () => window.removeEventListener('focus', back);
  }, [q]);
  // Ken on this computer looks until the app is connected (web.py _watch_app); this only asks Ken whether it still is.
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(() => api('/api/account').then((r) => { if (!(r.watching || []).includes(waiting)) { setWaiting(''); setLanded(waiting); load(); } }).catch(() => {}), 2000);
    return () => clearInterval(t);
  }, [waiting, q]);
  const [landed, setLanded] = useState('');  // the app Ken stopped looking for: connected, unless they gave up
  useEffect(() => {
    const done = landed && data?.connected?.find((c) => c.slug === landed);
    if (!done) return;
    setLanded(''); loadMine(true); setTab('connected'); notify(`${done.name} is connected ✓`);
  }, [data, landed]);
  useEffect(() => { const t = setTimeout(() => load(q), 300); return () => clearTimeout(t); }, [q]);
  const connect = async (slug) => {
    setBusy(slug);
    try {
      if (mac) {
        const body = await api('/api/account/apps/connect', { json: { app: slug, name: data?.apps?.find((a) => a.slug === slug)?.name || slug } });
        window.open(body.url, '_blank', 'noopener');  // the app's own sign-in, in their browser
        setBusy(''); setWaiting(slug);
        return;
      }
      const r = await fetch('/account/apps/connect.json', { method: 'POST', credentials: 'same-origin', body: new URLSearchParams({ app: slug }) });
      const body = await r.json().catch(() => ({}));
      if (!r.ok || !body.url) throw new Error(body.error || "Couldn't start connecting just now. Try again.");
      location.href = body.url;  // the app's own sign-in; it comes back to Settings → Apps
    } catch (e) { notify(e.message); setBusy(''); }
  };
  const fromSite = (data?.connected || []).map((a) => ({ slug: a.slug, name: a.name, accounts: (a.account_list || []).slice().reverse()
    .map((x, i) => ({ id: x.id, label: x.label || `Account ${i + 1}${x.connected_at ? ' · connected ' + new Date(x.connected_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : ''}`, via: 'host' })) }));
  const naming = mine === null; // Ken hasn't said whose accounts these are yet (first look in this browser)
  // Ken's list names the accounts; an app the site has that Ken hasn't caught up on yet (just connected) still shows.
  const named = mine ? mine.filter((a) => a.accounts?.length) : null;
  const connected = [...(named ? [...named, ...fromSite.filter((s) => !named.some((m) => m.slug === s.slug))] : fromSite),
    ...(mail?.length ? [{ slug: 'imap', name: 'IMAP', accounts: mail.map((m) => ({ id: m.address, label: m.address, via: 'imap' })) }] : []),
    ...(appleInfo?.connected ? [{ slug: 'apple-calendar', name: 'Apple Calendar', single: true, accounts: [{ id: 'apple-calendar', label: 'Apple Calendar', via: 'apple' }] }] : [])];
  const logo = (a, size) => a.slug === 'imap' ? html`<i class="imap-logo">${Glyph('mail')}</i>` : a.slug === 'apple-calendar' ? html`<i class="imap-logo">${Glyph('calendar')}</i>`
    : html`<img src=${'/app-logos/' + a.slug} alt="" width=${size} height=${size} loading="lazy"/>`;
  const add = (slug) => slug === 'imap' ? setImap(true) : slug === 'apple-calendar' ? (setTab('find'), setAppleForm(true)) : connect(slug);
  // The upgrade card (people still on Agent37's apps whom the site's rollout includes): moves them to Ken's own apps
  // server with no restart, then the same spot lists the apps they had, to reconnect. It stays until they upgrade.
  const upgrade = async () => {
    setBusy('upgrade');
    try {
      const r = await fetch('/account/apps/upgrade.json', { method: 'POST', credentials: 'same-origin', body: new URLSearchParams({}) });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "Couldn't upgrade just now. Try again in a minute.");
      // Ken asks the site where its apps are now (at once, not at its next check-in); an older Ken just waits for that.
      await api('/api/apps/refresh', { json: {}, timeout: 30000 }).catch(() => {}); load(); loadMine(true);
    } catch (e) { notify(e.message); }
    finally { setBusy(''); }
  };
  const disconnect = async (app, account) => {
    setBusy(`off:${account.id}`);
    try {
      if (account.via === 'imap' || account.via === 'apple') {}
      else if (account.via === 'apps') await api('/api/apps/disconnect', { json: { app: app.slug, account: account.id } });
      else if (mac) await api('/api/account/apps/disconnect', { json: { id: account.id } });
      else {
        const r = await fetch('/account/apps/disconnect.json', { method: 'POST', credentials: 'same-origin', body: new URLSearchParams({ id: account.id }) });
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "Couldn't disconnect that account just now.");
      }
      if (account.via === 'imap') gotConnections(await api(`/api/connections/email?address=${encodeURIComponent(account.id)}`, { method: 'DELETE' }));
      else if (account.via === 'apple') gotConnections(await api(`/api/connections/calendar?index=${appleIndex}`, { method: 'DELETE' }));
      else { await loadMine(true); load(); }
      setAsking('');
    } catch (e) { notify(e.message); }
    finally { setBusy(''); }
  };
  return html`<p class="np-help">Let Ken use Gmail, Calendar, Slack, Notion and 1,700+ more apps. Ken asks before it sends or changes anything.</p>
    ${data?.upgrade && html`<div class="apps-upgrade"><b class="apps-upgrade-title">Upgrade your app connections</b>
      <p class="apps-upgrade-text">Faster and more reliable, and Ken can post photos and videos for you. You'll reconnect your apps once${data.connected?.length ? html`: <b>${data.connected.map((a) => a.name).join(', ')}</b>, one tap each` : ''}. It takes about a minute, and they keep working until you do.</p>
      <button class="btn sm primary" disabled=${!!busy} onClick=${upgrade}>${busy === 'upgrade' ? 'Upgrading…' : 'Upgrade and reconnect'}</button></div>`}
    ${data?.reconnect?.length > 0 && html`<div class="apps-reconnect"><p class="np-help"><b>Reconnect</b><br/>I've upgraded how I connect to your apps. Reconnect these once and everything works as before.</p>
      <div class="apps-grid">${data.reconnect.map((a) => html`<div class="apps-row" data-name=${a.name}><img src=${a.logo} alt="" width="22" height="22" loading="lazy"/><span class="app-name">${a.name}${a.accounts?.length > 0 && html` <small>${a.accounts.join(', ')}</small>`}</span>
        <button class="btn sm primary" disabled=${!!busy} onClick=${() => connect(a.slug)}>${busy === a.slug ? 'Opening…' : 'Reconnect'}</button></div>`)}</div></div>`}
    <div class="segmented apps-tabs" role="radiogroup" aria-label="Apps" onKeyDown=${moveChoice}>${[['find', 'Find apps'], ['connected', `Connected${connected.length ? ' · ' + connected.length : ''}`]].map(([id, label]) => html`<button role="radio" tabindex=${tab === id ? 0 : -1} aria-checked=${tab === id} onClick=${() => setTab(id)}>${label}</button>`)}</div>
    ${tab === 'connected' && !connected.length && html`<p class="np-note">Nothing connected yet. <button class="text-action" onClick=${() => setTab('find')}>Find apps</button></p>`}
    ${tab === 'connected' && connected.length > 0 && html`<div class="app-accounts">${connected.map((a) => html`<div class="app-group">
      <div class="app-head">${logo(a, 22)}<span>${a.name}</span>${a.accounts.length > 1 && html`<small>${a.accounts.length} accounts</small>`}</div>
      ${a.accounts.map((x) => html`<div class="app-account"><span class="conn-on"><i></i>${naming ? html`<span class="app-account-name naming" aria-label="Loading"></span>` : html`<span class="app-account-name">${x.label}</span>`}</span>${naming ? '' : asking === x.id
        ? html`<span class="app-confirm"><button class="btn sm" disabled=${!!busy} onClick=${() => disconnect(a, x)}>${busy === 'off:' + x.id ? 'Disconnecting…' : 'Disconnect'}</button><button class="text-action" disabled=${!!busy} onClick=${() => setAsking('')}>Keep</button></span>`
        : html`<button class="text-action" disabled=${!!busy} aria-label=${`Disconnect ${a.name}: ${x.label}`} onClick=${() => setAsking(x.id)}>Disconnect</button>`}</div>`)}
      ${!a.single && html`<button class="app-add" disabled=${!!busy} onClick=${() => add(a.slug)}>${busy === a.slug ? 'Opening…' : html`${Icon.plus} Add another account`}</button>`}
    </div>`)}</div>`}
    ${tab === 'find' && html`<input class="apps-search" type="text" inputmode="search" placeholder="Search 1,700+ apps" aria-label="Search apps" value=${q} onInput=${(e) => setQ(e.target.value)}/>
    ${imap && html`<div class="apps-imap"><div class="app-head">${logo({ slug: 'imap' })}<span>Connect an inbox over IMAP</span></div>
      <${EmailForm} onDone=${(r) => { setMail(r.emails); setImap(false); }} onCancel=${() => setImap(false)}/></div>`}
    ${appleForm && html`<div class="apps-imap"><div class="app-head">${logo({ slug: 'apple-calendar' })}<span>Connect Apple Calendar</span></div>
      <${AppleCalendarForm} info=${appleInfo} onDone=${(r) => { gotConnections(r); setAppleForm(false); }} onCancel=${() => setAppleForm(false)}/></div>`}
    ${error ? html`<p class="connect-error" role="alert">${error} <button class="text-action" onClick=${() => load()}>Try again</button></p>` : !data ? html`<p class="np-note">Loading…</p>`
      : data.apps.length || imapShown || appleShown ? html`<div class="apps-grid">${data.apps.map((a) => html`<div class="apps-row" data-name=${a.name}><img src=${a.logo} alt="" width="22" height="22" loading="lazy"/><span class="app-name" tabindex="0" onMouseEnter=${fullName} onFocus=${fullName}>${a.name}</span>${a.connected
          ? html`<span class="conn-on"><i></i>Connected</span>` : html`<button class="btn sm" disabled=${!!busy} onClick=${() => connect(a.slug)}>${busy === a.slug ? 'Opening…' : waiting === a.slug ? 'Finish in your browser' : 'Connect'}</button>`}</div>`)}${imapShown && html`<div class="apps-row">${logo({ slug: 'imap' })}<span>IMAP</span>${mail?.length
          ? html`<span class="conn-on"><i></i>Connected</span>` : html`<button class="btn sm" disabled=${imap} onClick=${() => setImap(true)}>Connect</button>`}</div>`}${appleShown && html`<div class="apps-row">${logo({ slug: 'apple-calendar' })}<span>Apple Calendar</span>${appleInfo.connected
          ? html`<span class="conn-on"><i></i>Connected</span>` : html`<button class="btn sm" disabled=${appleForm} onClick=${() => setAppleForm(true)}>Connect</button>`}</div>`}</div>`
      : html`<p class="np-note">No app called "${q}".</p>`}`}`;
}

// Settings → Apps on their own computer. Apps belong to their Ken account (the same one as the website and the phone
// app) and come with Ken Pro: signed out, one line and Sign in; signed in without Pro, the price and Upgrade; on Pro,
// the same Apps list as Ken in the cloud. Signing in happens in their browser; both sides show the same code.
const APPS_TASTE = [['gmail', 'Gmail'], ['googlecalendar', 'Google Calendar'], ['instagram', 'Instagram'], ['notion', 'Notion'], ['slack', 'Slack'], ['youtube', 'YouTube']];
function MacApps() {
  const [me, setMe] = useState(() => cached('account')), [busy, setBusy] = useState('');
  const got = (r) => { setMe(r); keep('account', r); return r; };
  const ask = (action) => api('/api/account', { json: { action }, timeout: 30000 }).then(got);
  const look = () => api('/api/account?fresh=1', { timeout: 30000 }).then(got).catch(() => setMe((m) => m || { signed_in: false }));
  useEffect(() => { look(); }, []);
  // Waiting on their browser (signing in, or upgrading): ask again every few seconds, and when they come back.
  const pending = !!me?.signing_in, upgrade = me?.signed_in && me.apps !== 'ready';
  useEffect(() => {
    if (!pending) return;
    const t = setInterval(() => ask('check').catch(() => {}), 2500);
    return () => clearInterval(t);
  }, [pending]);
  useEffect(() => {
    if (!upgrade) return;
    const back = () => { if (!document.hidden) look(); };
    window.addEventListener('focus', back);
    return () => window.removeEventListener('focus', back);
  }, [upgrade]);
  const run = async (what, action) => {
    setBusy(what);
    try { const r = await action(); if (what === 'signin' && r.signing_in) window.open(r.signing_in.url, '_blank', 'noopener'); }
    catch (e) { notify(e.message); }
    finally { setBusy(''); }
  };
  const price = `${me?.pro_name || 'Ken Pro'}, $${me?.pro_usd || 19} a month`;
  const taste = html`<div class="apps-grid apps-taste" aria-hidden="true">${APPS_TASTE.map(([slug, name]) => html`<div class="apps-row"><img src=${'/app-logos/' + slug} alt="" width="22" height="22" loading="lazy"/><span>${name}</span></div>`)}</div>`;
  const who = me?.signed_in && html`<p class="np-note account-line">Signed in as ${me.email}${me.plan ? ` · ${me.plan}` : ''} <button class="text-action" disabled=${!!busy} onClick=${() => run('signout', () => ask('signout'))}>Sign out</button></p>`;
  if (!me) return html`<p class="np-note">Loading…</p>`;
  if (me.signed_in && me.apps === 'ready') return html`<${HostedApps} mac=${look}/>${who}`;
  const help = html`<p class="np-help">Let Ken use Gmail, Calendar, Instagram and 1,700+ more apps. Ken asks before it sends or changes anything.</p>`;
  if (pending) return html`${help}<div class="apps-upgrade"><b class="apps-upgrade-title">Finish signing in in your browser</b>
    <p class="apps-upgrade-text">Check that the page shows this code: <b class="account-code">${me.signing_in.code}</b></p>
    <span class="account-actions"><a class="text-action" href=${me.signing_in.url} target="_blank" rel="noopener">Open the page again</a><button class="text-action" onClick=${() => run('cancel', () => ask('cancel'))}>Cancel</button></span></div>`;
  if (!me.signed_in) return html`${help}<div class="apps-upgrade"><b class="apps-upgrade-title">Apps come with ${price}</b>
    <p class="apps-upgrade-text">Sign in to your Ken account to connect them. The same account as the website and the phone app.</p>
    <button class="btn sm primary" disabled=${!!busy} onClick=${() => run('signin', () => ask('signin'))}>${busy === 'signin' ? 'Opening…' : 'Sign in'}</button></div>${taste}`;
  const card = me.apps === 'upgrade' ? html`<div class="apps-upgrade"><b class="apps-upgrade-title">Apps come with ${price}</b>
      <p class="apps-upgrade-text">Upgrade and your apps show up here by themselves.</p>
      <a class="btn sm primary" href=${me.upgrade_url} target="_blank" rel="noopener">Upgrade to Pro</a></div>`
    : html`<div class="apps-upgrade"><b class="apps-upgrade-title">${me.apps === 'update' ? 'Your apps need a one-time update' : 'Your Ken account is still being set up'}</b>
      <p class="apps-upgrade-text">${me.apps === 'update' ? html`Open Settings → Apps on <a class="text-action" href=${me.site + '/ken#/settings/apps'} target="_blank" rel="noopener">kencomputer.dev</a> and update them once. They show up here after.` : 'Your apps show up here in a minute or two.'}</p></div>`;
  return html`${help}${card}${taste}${who}`;
}

// Hosted Ken's Settings → Phone: three tabs, iPhone and Android (the app: a code to scan from a computer, the store
// button on a phone) and Telegram. Each code is its store link, made once (npx qrcode -t svg -e M -q 1 <link>).
const IPHONE_APP = 'https://apps.apple.com/app/id6830192469';
const ANDROID_APP = 'https://play.google.com/store/apps/details?id=dev.kencomputer.app';
const ANDROID_QR = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 39 39" shape-rendering="crispEdges"><path fill="#ffffff" d="M0 0h39v39H0z"/><path stroke="#000000" d="M1 1.5h7M9 1.5h1M13 1.5h5M20 1.5h2M28 1.5h2M31 1.5h7M1 2.5h1M7 2.5h1M10 2.5h1M12 2.5h1M17 2.5h4M22 2.5h1M24 2.5h2M29 2.5h1M31 2.5h1M37 2.5h1M1 3.5h1M3 3.5h3M7 3.5h1M11 3.5h5M18 3.5h2M22 3.5h1M25 3.5h1M27 3.5h2M31 3.5h1M33 3.5h3M37 3.5h1M1 4.5h1M3 4.5h3M7 4.5h1M9 4.5h2M12 4.5h1M14 4.5h2M17 4.5h1M21 4.5h1M25 4.5h5M31 4.5h1M33 4.5h3M37 4.5h1M1 5.5h1M3 5.5h3M7 5.5h1M9 5.5h2M13 5.5h3M18 5.5h2M23 5.5h2M26 5.5h4M31 5.5h1M33 5.5h3M37 5.5h1M1 6.5h1M7 6.5h1M9 6.5h1M12 6.5h7M20 6.5h2M26 6.5h1M29 6.5h1M31 6.5h1M37 6.5h1M1 7.5h7M9 7.5h1M11 7.5h1M13 7.5h1M15 7.5h1M17 7.5h1M19 7.5h1M21 7.5h1M23 7.5h1M25 7.5h1M27 7.5h1M29 7.5h1M31 7.5h7M9 8.5h1M12 8.5h2M22 8.5h1M25 8.5h1M1 9.5h1M5 9.5h1M7 9.5h3M11 9.5h7M20 9.5h2M24 9.5h2M28 9.5h7M37 9.5h1M1 10.5h1M3 10.5h1M5 10.5h1M12 10.5h1M14 10.5h2M18 10.5h3M23 10.5h1M25 10.5h5M33 10.5h2M36 10.5h1M1 11.5h1M3 11.5h2M7 11.5h1M10 11.5h1M12 11.5h5M19 11.5h2M22 11.5h1M24 11.5h1M26 11.5h5M32 11.5h4M1 12.5h1M4 12.5h2M8 12.5h2M11 12.5h1M15 12.5h10M27 12.5h4M33 12.5h4M1 13.5h1M5 13.5h4M11 13.5h1M13 13.5h3M17 13.5h2M22 13.5h2M25 13.5h1M30 13.5h2M34 13.5h4M3 14.5h2M6 14.5h1M10 14.5h3M14 14.5h1M16 14.5h2M19 14.5h1M22 14.5h1M24 14.5h6M33 14.5h2M4 15.5h5M10 15.5h2M15 15.5h4M24 15.5h2M27 15.5h2M32 15.5h4M1 16.5h1M3 16.5h3M8 16.5h2M11 16.5h6M18 16.5h2M23 16.5h3M27 16.5h1M32 16.5h2M35 16.5h1M1 17.5h2M4 17.5h1M7 17.5h1M9 17.5h5M15 17.5h2M19 17.5h2M23 17.5h3M29 17.5h4M34 17.5h2M1 18.5h3M6 18.5h1M10 18.5h2M14 18.5h2M17 18.5h1M20 18.5h3M25 18.5h1M28 18.5h2M33 18.5h4M2 19.5h2M5 19.5h1M7 19.5h2M10 19.5h1M12 19.5h1M17 19.5h3M21 19.5h1M24 19.5h1M27 19.5h2M31 19.5h1M33 19.5h1M35 19.5h1M2 20.5h3M8 20.5h1M10 20.5h2M13 20.5h1M18 20.5h1M22 20.5h1M24 20.5h1M28 20.5h1M30 20.5h1M32 20.5h2M35 20.5h2M1 21.5h2M4 21.5h2M7 21.5h1M11 21.5h2M16 21.5h1M18 21.5h1M20 21.5h1M22 21.5h2M25 21.5h1M28 21.5h1M30 21.5h3M35 21.5h1M6 22.5h1M10 22.5h1M12 22.5h2M16 22.5h4M23 22.5h2M26 22.5h4M32 22.5h2M1 23.5h2M4 23.5h2M7 23.5h1M11 23.5h1M13 23.5h1M16 23.5h1M19 23.5h1M21 23.5h6M28 23.5h2M31 23.5h5M2 24.5h1M4 24.5h1M6 24.5h1M8 24.5h1M10 24.5h1M12 24.5h3M16 24.5h2M22 24.5h1M25 24.5h1M30 24.5h4M35 24.5h1M37 24.5h1M2 25.5h1M5 25.5h3M13 25.5h5M20 25.5h2M24 25.5h1M27 25.5h2M30 25.5h3M34 25.5h3M1 26.5h4M10 26.5h2M13 26.5h1M19 26.5h2M23 26.5h2M26 26.5h4M32 26.5h3M4 27.5h1M7 27.5h1M9 27.5h2M12 27.5h5M18 27.5h3M23 27.5h2M27 27.5h2M30 27.5h1M33 27.5h3M3 28.5h1M5 28.5h1M12 28.5h1M16 28.5h9M27 28.5h1M32 28.5h1M35 28.5h1M1 29.5h3M7 29.5h2M11 29.5h1M13 29.5h1M15 29.5h1M18 29.5h1M21 29.5h3M25 29.5h1M27 29.5h7M35 29.5h1M37 29.5h1M9 30.5h1M15 30.5h3M22 30.5h1M24 30.5h1M27 30.5h1M29 30.5h1M33 30.5h1M36 30.5h1M1 31.5h7M9 31.5h2M12 31.5h3M16 31.5h1M18 31.5h1M21 31.5h1M24 31.5h4M29 31.5h1M31 31.5h1M33 31.5h1M36 31.5h1M1 32.5h1M7 32.5h1M11 32.5h1M16 32.5h6M23 32.5h1M28 32.5h2M33 32.5h3M37 32.5h1M1 33.5h1M3 33.5h3M7 33.5h1M9 33.5h7M19 33.5h1M23 33.5h1M29 33.5h7M37 33.5h1M1 34.5h1M3 34.5h3M7 34.5h1M11 34.5h2M15 34.5h1M17 34.5h1M20 34.5h2M24 34.5h1M27 34.5h2M30 34.5h3M34 34.5h1M37 34.5h1M1 35.5h1M3 35.5h3M7 35.5h1M11 35.5h3M15 35.5h1M17 35.5h3M21 35.5h2M24 35.5h5M31 35.5h1M35 35.5h1M1 36.5h1M7 36.5h1M11 36.5h1M13 36.5h1M15 36.5h1M18 36.5h1M22 36.5h1M24 36.5h1M28 36.5h1M30 36.5h1M33 36.5h1M35 36.5h2M1 37.5h7M9 37.5h3M16 37.5h1M18 37.5h1M20 37.5h3M25 37.5h1M28 37.5h1M30 37.5h1M32 37.5h1M34 37.5h4"/></svg>';
const IPHONE_QR = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 31 31" shape-rendering="crispEdges"><path fill="#ffffff" d="M0 0h31v31H0z"/><path stroke="#000000" d="M1 1.5h7m1 0h1m2 0h2m2 0h5m2 0h7M1 2.5h1m5 0h1m1 0h2m2 0h1m1 0h2m2 0h1m3 0h1m5 0h1M1 3.5h1m1 0h3m1 0h1m5 0h4m2 0h3m1 0h1m1 0h3m1 0h1M1 4.5h1m1 0h3m1 0h1m1 0h2m1 0h2m4 0h1m1 0h1m2 0h1m1 0h3m1 0h1M1 5.5h1m1 0h3m1 0h1m2 0h1m3 0h1m3 0h1m1 0h1m2 0h1m1 0h3m1 0h1M1 6.5h1m5 0h1m2 0h3m2 0h1m4 0h2m1 0h1m5 0h1M1 7.5h7m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h1m1 0h7M9 8.5h1m4 0h2m2 0h3M1 9.5h1m1 0h2m1 0h3m1 0h1m1 0h8m3 0h1m2 0h1m1 0h2M1 10.5h2m5 0h1m2 0h1m1 0h1m3 0h1m2 0h4m1 0h1m3 0h1M3 11.5h11m1 0h1m1 0h2m3 0h2m1 0h1m1 0h2M1 12.5h1m1 0h3m5 0h1m1 0h4m12 0h1M1 13.5h1m1 0h2m1 0h2m1 0h1m1 0h2m5 0h1m5 0h1m1 0h2M1 14.5h2m2 0h1m2 0h1m5 0h1m2 0h4m2 0h1m3 0h3M3 15.5h3m1 0h3m5 0h3m2 0h1m2 0h1m3 0h3M2 16.5h1m1 0h2m2 0h4m2 0h1m1 0h2m1 0h3m3 0h1m2 0h1M1 17.5h2m2 0h1m1 0h2m1 0h1m1 0h2m6 0h3m2 0h2m1 0h1M2 18.5h1m1 0h3m1 0h1m1 0h2m1 0h2m2 0h2m3 0h1m1 0h1m1 0h3M1 19.5h1m2 0h1m2 0h3m3 0h1m2 0h3m2 0h2m2 0h1m1 0h1M3 20.5h2m5 0h2m4 0h1m1 0h2m4 0h1m2 0h1M2 21.5h1m2 0h3m4 0h1m1 0h1m1 0h12M9 22.5h1m3 0h3m2 0h2m1 0h1m3 0h5M1 23.5h7m1 0h2m2 0h2m1 0h1m1 0h1m1 0h2m1 0h1m1 0h2m1 0h1M1 24.5h1m5 0h1m1 0h5m2 0h2m1 0h1m1 0h1m3 0h2m1 0h2M1 25.5h1m1 0h3m1 0h1m2 0h1m2 0h1m1 0h1m2 0h1m2 0h5m1 0h1m1 0h1M1 26.5h1m1 0h3m1 0h1m1 0h8m1 0h1m2 0h2m2 0h2m1 0h1M1 27.5h1m1 0h3m1 0h1m1 0h2m2 0h2m2 0h1m1 0h1m1 0h2m1 0h1m2 0h1m1 0h1M1 28.5h1m5 0h1m2 0h1m1 0h1m1 0h3m2 0h1m1 0h2m1 0h3m1 0h1M1 29.5h7m1 0h1m2 0h1m1 0h2m1 0h2m1 0h2m2 0h1m3 0h1"/></svg>';
function HostedPhone() {
  // On an Android phone, its own app comes first.
  const [tab, setTab] = useState(() => /Android/i.test(navigator.userAgent) ? 'android' : 'iphone');
  return html`<div class="segmented phone-tabs" role="radiogroup" aria-label="Phone" onKeyDown=${moveChoice}>${[['iphone', 'iPhone'], ['android', 'Android'], ['telegram', 'Telegram']].map(([id, label]) => html`<button role="radio" tabindex=${tab === id ? 0 : -1} aria-checked=${tab === id} onClick=${() => setTab(id)}>${label}</button>`)}</div>
    ${tab === 'iphone' ? html`<p class="np-help">Ken on your iPhone: chat, get Ken's messages as notifications, and send it photos and files. Sign in with the same account.</p>
      <div class="tg-connect"><p class="np-help tg-scan">Scan this with your iPhone's camera.</p><div class="tg-qr" dangerouslySetInnerHTML=${{ __html: IPHONE_QR }}></div>
        <a class="btn primary" href=${IPHONE_APP} target="_blank" rel="noopener">Get it on the App Store</a></div>`
      : tab === 'android' ? html`<p class="np-help">Ken on your Android phone: chat, get Ken's messages as notifications, and send it photos and files. Sign in with the same account.</p>
      <div class="tg-connect"><p class="np-help tg-scan">Scan this with your Android phone's camera.</p><div class="tg-qr" dangerouslySetInnerHTML=${{ __html: ANDROID_QR }}></div>
        <a class="btn primary" href=${ANDROID_APP} target="_blank" rel="noopener">Get it on Google Play</a></div>`
      : html`<${HostedTelegram}/>`}`;
}

// Hosted Ken's Settings → Telegram: a code to scan with the phone (a button on the phone itself), right here; it
// says Connected by itself once they press Start in Telegram.
function HostedTelegram() {
  const [linked, setLinked] = useState(null), [link, setLink] = useState(null), [error, setError] = useState(''), [busy, setBusy] = useState(false);
  const check = () => fetch('/account/telegram/status.json', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : Promise.reject()).then((r) => setLinked(r.linked));
  useEffect(() => { check().catch(() => setError("Couldn't check Telegram just now.")); }, []);
  useEffect(() => { if (!link || linked) return; const t = setInterval(() => check().catch(() => {}), 3000); const end = setTimeout(() => { clearInterval(t); setLink(null); setError('That code expired. Press Connect Telegram again.'); }, 1800000); return () => { clearInterval(t); clearTimeout(end); }; }, [link, linked]);
  const start = async () => {
    setBusy(true); setError('');
    try { const r = await fetch('/account/telegram/link.json', { method: 'POST', credentials: 'same-origin' }); const body = await r.json().catch(() => ({})); if (!r.ok || !body.url) throw new Error(body.error || "Telegram isn't available just now."); setLink(body); }
    catch (e) { setError(e.message); } finally { setBusy(false); }
  };
  const stop = async () => { setBusy(true); try { await fetch('/account/telegram/disconnect', { method: 'POST', credentials: 'same-origin' }); await check(); setLink(null); } catch { setError("Couldn't disconnect just now."); } finally { setBusy(false); } };
  return html`<p class="np-help">Talk to Ken in Telegram too. Same Ken, same memory, and it can message you there (your morning brief, reminders, finished jobs).</p>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    ${linked === null && !error ? html`<p class="np-note">Loading…</p>`
      : linked ? html`<div class="conn-list"><div><span class="conn-on"><i></i>Connected</span><button class="text-action" disabled=${busy} onClick=${stop}>Disconnect</button></div></div>`
      : link ? html`<div class="tg-connect"><p class="np-help tg-scan">Scan this with your phone's camera. Telegram opens; press Start.</p><div class="tg-qr" dangerouslySetInnerHTML=${{ __html: link.qr }}></div>
          <a class="btn primary" href=${link.url} target="_blank" rel="noopener">Open Telegram</a><p class="np-note" role="status">Waiting for you to press Start…</p></div>`
      : html`<button class="btn primary" disabled=${busy} onClick=${start}>${busy ? 'Getting a code…' : 'Connect Telegram'}</button>`}`;
}

// Ken's jobs, the same in Settings and the Brain: what each does in a line, when, and on or off.
// When a job runs, in words: "Every day", "Mon, Wed, Fri", or a one-time job's day ("Tomorrow", "Sat, Oct 31").
const DAY_NAMES = { mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday' };
function jobWhen(j) {
  if (j.date) {
    const day = new Date(j.date + 'T00:00'), today = new Date(); today.setHours(0, 0, 0, 0);
    const ahead = Math.round((day - today) / 86400000);
    return ahead === 0 ? 'Today' : ahead === 1 ? 'Tomorrow' : day.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
  }
  const days = String(j.days || 'daily').toLowerCase();
  if (days === 'daily') return 'Every day';
  if (days === 'weekdays') return 'Weekdays';
  const list = days.split(/[\s,]+/).map((d) => DAY_NAMES[d.slice(0, 3)]).filter(Boolean);
  return list.length === 1 ? list[0] + 's' : list.map((d) => d.slice(0, 3)).join(', ');
}

// To change what a job does, tell Ken.
function JobList({ jobs, change }) {
  const [log, setLog] = useState(null);
  const name = (j) => (!j.agent && JOB_NAMES[j.name]) || j.name.replace(/-/g, ' ').replace(/^./, (c) => c.toUpperCase());
  const about = (j) => (j.agent_name ? j.agent_name + ' · ' : '') + ((!j.agent && JOB_HELP[j.name]) || j.summary || '');
  return html`<div class="job-list">${jobs.map((j) => html`<div class="job" key=${(j.agent || '') + ':' + j.name}>
    <div class="job-row">
      <div class="job-name"><b>${name(j)}</b><span>${about(j)}</span></div>
      <span class="job-when">${jobWhen(j)}</span>
      <input class="job-time" type="time" aria-label="Time" value=${j.time} disabled=${!j.on} onChange=${(e) => e.target.value && change(j, { time: e.target.value })}/>
      <input class="job-switch" type="checkbox" role="switch" aria-label=${j.on ? 'On' : 'Off'} checked=${j.on} onChange=${(e) => change(j, { on: e.target.checked })}/>
    </div>
    <button class="text-action job-log-open" onClick=${() => setLog(j)}>Last run’s log</button>
  </div>`)}
  ${log && html`<${Modal} wide closeX title=${`${name(log)}: last run`} onClose=${() => setLog(null)}><${JobLog} url=${`/api/jobs/${encodeURIComponent(log.name)}/log`}/><//>`}</div>`;
}

// Report a problem (the flag in the header, "Report it" on a page error, Settings → Send feedback): words, plus on
// Ken's site a screenshot or a few seconds of the screen, taken right here, or pictures from their files. The page's
// address, the browser and recent errors go with it. The Mac app sends the words.
const REPORT_MAX = 15 * 1024 * 1024, REPORT_FILES = 4, RECORD_SECONDS = 30;
const sizeLabel = (n) => n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
const mmss = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
// The browser asks which tab, window or screen to share, this tab first.
const shareScreen = () => navigator.mediaDevices.getDisplayMedia({ video: { displaySurface: 'browser', frameRate: 15 }, audio: false,
  preferCurrentTab: true, selfBrowserSurface: 'include', surfaceSwitching: 'exclude' });
const declined = (e) => e?.name === 'NotAllowedError' || e?.name === 'AbortError';
function ReportProblem({ onClose }) {
  const [text, setText] = useState(''), [email, setEmail] = useState(''), [files, setFiles] = useState([]);
  const [mode, setMode] = useState(''), [seconds, setSeconds] = useState(0);  // mode: '' | 'shot' (dialog hidden) | 'recording'
  const [progress, setProgress] = useState(null), [sent, setSent] = useState(false), [error, setError] = useState('');
  const stopRef = useRef(null), picker = useRef(null), filesRef = useRef(files);
  filesRef.current = files;
  useEffect(() => () => { stopRef.current?.(); filesRef.current.forEach((f) => f.url.startsWith('blob:') && URL.revokeObjectURL(f.url)); }, []);
  const capture = HOSTED && !!navigator.mediaDevices?.getDisplayMedia;
  // Pictures preview as data: URLs (the page only shows images from itself or data:); recordings play from blob:.
  const preview = (file) => file.type.startsWith('video/') ? Promise.resolve(URL.createObjectURL(file))
    : new Promise((ok) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => ok(''); r.readAsDataURL(file); });
  const add = async (list) => {
    const ready = await Promise.all(list.map(async (file) => ({ file, url: await preview(file) })));
    setFiles((now) => [...now, ...ready].slice(0, REPORT_FILES));
  };
  const remove = (i) => setFiles((now) => { if (now[i].url.startsWith('blob:')) URL.revokeObjectURL(now[i].url); return now.filter((_, k) => k !== i); });
  const total = files.reduce((n, f) => n + f.file.size, 0), full = files.length >= REPORT_FILES;
  const stamp = () => new Date().toISOString().slice(0, 19).replace(/[T:]/g, '-');
  // The screen without this dialog on it: hidden while the picture is taken.
  const screenshot = async () => {
    setError('');
    let stream;
    try {
      stream = await shareScreen();
      setMode('shot');
      const video = Object.assign(document.createElement('video'), { srcObject: stream, muted: true, playsInline: true });
      await video.play();
      await new Promise((ok) => setTimeout(ok, 500));
      const canvas = Object.assign(document.createElement('canvas'), { width: video.videoWidth, height: video.videoHeight });
      canvas.getContext('2d').drawImage(video, 0, 0);
      const blob = await new Promise((ok) => canvas.toBlob(ok, 'image/png'));
      await add([new File([blob], `screenshot-${stamp()}.png`, { type: 'image/png' })]);
    } catch (e) { if (!declined(e)) setError('Couldn’t take a screenshot. Add one from your files instead.'); }
    finally { stream?.getTracks().forEach((t) => t.stop()); setMode(''); }
  };
  // Up to 30 seconds of the screen while they show what went wrong; a small Stop pill stays on top.
  const record = async () => {
    setError('');
    let stream;
    try { stream = await shareScreen(); }
    catch (e) { if (!declined(e)) setError('Couldn’t record the screen. Add a video from your files instead.'); return; }
    const type = ['video/mp4', 'video/webm;codecs=vp9', 'video/webm'].find((t) => MediaRecorder.isTypeSupported(t)) || '';
    const rec = new MediaRecorder(stream, { ...(type && { mimeType: type }), videoBitsPerSecond: 1500000 });
    const parts = [];
    let timer;
    rec.ondataavailable = (e) => { if (e.data.size) parts.push(e.data); };
    rec.onstop = () => {
      clearInterval(timer);
      stream.getTracks().forEach((t) => t.stop());
      stopRef.current = null;
      const kind = (rec.mimeType || type || 'video/webm').split(';')[0];
      if (parts.length) add([new File(parts, `recording-${stamp()}.${kind === 'video/mp4' ? 'mp4' : 'webm'}`, { type: kind })]);
      setMode('');
    };
    const stop = () => { if (rec.state !== 'inactive') rec.stop(); };
    stopRef.current = stop;
    stream.getVideoTracks()[0].addEventListener('ended', stop);  // "Stop sharing" in the browser's own bar
    const began = Date.now();
    setSeconds(0); setMode('recording');
    timer = setInterval(() => { const s = Math.floor((Date.now() - began) / 1000); setSeconds(s); if (s >= RECORD_SECONDS) stop(); }, 250);
    rec.start(1000);
  };
  const send = async () => {
    setError(''); setProgress(0);
    try {
      if (HOSTED) {
        const fd = new FormData();
        fd.append('text', text);
        fd.append('context', JSON.stringify({ page: location.href, browser: navigator.userAgent, screen: `${innerWidth}×${innerHeight}`, errors: RECENT_ERRORS }));
        for (const f of files) fd.append('file', f.file, f.file.name);
        await sendWithProgress('/api/feedback', fd, setProgress);
      } else await api('/api/feedback', { json: { text, email } });
      setSent(true);
    } catch (e) { setError(e.message); } finally { setProgress(null); }
  };
  if (mode === 'shot') return null;
  if (mode === 'recording') return html`<div class="rec-pill" role="status"><i></i><span>Recording ${mmss(seconds)} / ${mmss(RECORD_SECONDS)}</span><button class="btn sm primary" onClick=${() => stopRef.current?.()}>Stop</button></div>`;
  const glyph = (d) => html`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${d}/></svg>`;
  return html`<${Modal} title=${sent ? 'Thanks, it’s sent' : 'Report a problem'} onClose=${onClose} className="report" closeX>${sent
    ? html`<p class="np-help">It’s on its way to the people who make Ken.${HOSTED ? ' We reply to the email you signed in with.' : ''}</p>
      <div class="row np-actions"><button class="btn primary" onClick=${onClose}>Done</button></div>`
    : html`<p class="np-help">A bug, an idea, something you’d love Ken to do.${capture ? ' A screenshot or a few seconds of your screen helps us see it.' : ''}</p>
      <textarea class="np-input feedback-text" placeholder="What happened?" value=${text} onInput=${(e) => setText(e.target.value)}></textarea>
      ${!HOSTED && html`<input class="np-input" type="email" placeholder="Your email, if you'd like a reply (optional)" value=${email} onInput=${(e) => setEmail(e.target.value)}/>`}
      ${HOSTED && html`<div class="report-attach">
        ${capture && html`<button class="btn sm" disabled=${full} onClick=${screenshot}>${glyph('M4 8h3l2-3h6l2 3h3v11H4zM12 17a4 4 0 1 0 0-8 4 4 0 0 0 0 8z')}Screenshot</button>
          <button class="btn sm" disabled=${full} onClick=${record}>${glyph('M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z')}Record screen</button>`}
        <button class="btn sm" disabled=${full} onClick=${() => picker.current.click()}>${glyph('M21 11l-8.5 8.5a5 5 0 0 1-7-7L14 4a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4L15.5 7')}${capture ? 'Add a file' : 'Add a screenshot or video'}</button>
        <input ref=${picker} type="file" accept="image/*,video/*" multiple hidden onChange=${(e) => { add([...e.target.files]); e.target.value = ''; }}/>
      </div>
      ${files.length > 0 && html`<div class="report-files">${files.map((f, i) => html`<figure key=${f.file.name + f.file.size}>${f.file.type.startsWith('video/')
        ? html`<video src=${f.url} muted playsinline controls preload="metadata"></video>` : html`<img src=${f.url} alt=${f.file.name}/>`}
        <figcaption>${f.file.type.startsWith('video/') ? 'Recording' : 'Picture'} · ${sizeLabel(f.file.size)}</figcaption>
        <button class="report-x" aria-label=${'Remove ' + f.file.name} onClick=${() => remove(i)}><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button></figure>`)}</div>`}
      ${total > REPORT_MAX && html`<p class="connect-error" role="alert">That’s ${sizeLabel(total)}, more than 15 MB. Remove something or record a shorter clip.</p>`}
      <p class="np-note">Sent with it: this page’s address, your browser and any recent errors on this page.</p>`}
      ${progress !== null && files.length > 0 && html`<div class="upload-bar" role="progressbar" aria-valuenow=${Math.round(progress * 100)}><span style=${`width:${Math.round(progress * 100)}%`}></span></div>`}
      ${error && html`<p class="connect-error" role="alert">${error}</p>`}
      <div class="row np-actions"><button class="btn ghost" onClick=${onClose}>Cancel</button><button class="btn primary" disabled=${progress !== null || (!text.trim() && !files.length) || total > REPORT_MAX} onClick=${send}>${progress === null ? 'Send' : files.length ? `Sending… ${Math.round(progress * 100)}%` : 'Sending…'}</button></div>
      <p class="np-note">Anything urgent? Email <a class="text-action" href=${'mailto:' + HELP_EMAIL}>${HELP_EMAIL}</a>${FOUNDER_TELEGRAM && html` or <a class="text-action" href=${'https://t.me/' + FOUNDER_TELEGRAM} target="_blank" rel="noopener">message the founder on Telegram</a>`}.</p>`}<//>`;
}

// Settings → AI, under their own Claude or ChatGPT: how much of each limit is used and when it resets. The numbers
// come with Ken's replies, so showing them costs nothing; before the first reply there's nothing to show yet.
// When a limit resets, in this browser's own time zone (Ken's computer may be on another, a hosted one is on UTC):
// "today 22:00", "Fri 19:50" this week, "Nov 23" later.
function resetsWhen(w) {
  if (!w.resets_at) return w.reset;
  const t = new Date(w.resets_at * 1000), now = new Date();
  const clock = t.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (t.toDateString() === now.toDateString()) return `today ${clock}`;
  if (t - now < 6 * 86400000) return `${t.toLocaleDateString([], { weekday: 'short' })} ${clock}`;
  return t.toLocaleDateString([], { month: 'short', day: 'numeric' });
}
function PlanLimits({ windows, label }) {
  if (!windows.length) return html`<div class="ai-limits"><span class="ai-note">How much of your ${label} plan is used shows here after Ken’s next reply.</span></div>`;
  return html`<div class="ai-limits">${windows.map((w) => html`<div class=${'ai-limit' + (w.near ? ' near' : '')}>
    <span class="ai-limit-name">${w.label}</span>
    <span class="ai-bar" role="meter" aria-label=${`${w.label} limit used`} aria-valuemin="0" aria-valuemax="100" aria-valuenow=${Math.round(w.pct ?? 0)}><i style=${`width:${Math.min(100, Math.round(w.pct ?? 0))}%`}></i></span>
    <span class="ai-limit-text">${w.pct == null ? 'Near the limit' : `${Math.round(w.pct)}%`} · resets ${resetsWhen(w)}</span></div>`)}</div>`;
}

// An app name too long for its tile (past two lines) ends in "…"; hovering or tapping it shows the whole name.
const fullName = (e) => { const el = e.currentTarget; el.parentElement.classList.toggle('cut', el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth); };

// Each tab list or radio group takes one Tab stop.
function moveChoice(e) {
  if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
  const items = [...e.currentTarget.querySelectorAll('button')], index = items.indexOf(e.target);
  if (index < 0) return;
  const next = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: items.length - 1 }[e.key];
  if (next === undefined) return;
  e.preventDefault();
  const choice = items[(next + items.length) % items.length];
  choice.focus();
  choice.click();
}

function Settings({ onClose, onTab, toast, onAddTool, setup, onConnected, meta = {}, tab, stick, onStick, onStickSetup }) {
  const overlay = usePageOverlay();
  const [offAsk, setOffAsk] = useState(false), [me, setMe] = useState(null);
  // Who's signed in (Sign out, Delete account). Asked once Ken says it's in the cloud: Settings can open before that
  // answer (a reload on #/settings, Ken waking), and asked only at opening, the two buttons never came.
  useEffect(() => { if (meta.hosted) fetch('/account/me.json', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : null).then(setMe).catch(() => {}); }, [meta.hosted]);
  const [appearance, setAppearance] = useState(() => window.kenTheme.preference);
  useEffect(() => {
    const changed = () => setAppearance(window.kenTheme.preference);
    window.addEventListener('ken-theme-change', changed);
    return () => window.removeEventListener('ken-theme-change', changed);
  }, []);
  const [error, setError] = useState(''), [reconnect, setReconnect] = useState(() => (/^connect-(claude|codex)$/.test(tab || '') ? tab.slice(8) : '')), [update, setUpdate] = useState(null);
  useEffect(() => { window.kenDesktop?.updateStatus?.().then(setUpdate).catch(() => {}); return window.kenDesktop?.onUpdateState?.((s) => {
    if (s.state === 'ready') setUpdate((u) => ({ ...u, ready: s.version }));
    if (s.state === 'channel') setUpdate((u) => ({ ...u, channel: s.channel, ready: null }));
  }); }, []);

  const setTab = onTab;
  useEffect(() => { const esc = (e) => { if (e.key === 'Escape' && !document.querySelector('.modal')) onClose(); }; addEventListener('keydown', esc); return () => removeEventListener('keydown', esc); }, [onClose]);
  const [tools, setTools] = useState(null);
  const [privacy, setPrivacy] = useState(null), [limits, setLimits] = useState(null);
  useEffect(() => { api('/api/limits').then(setLimits).catch(() => {}); }, []);  // their plans' limits, from replies (no AI call)
  useEffect(() => { api('/api/privacy').then(setPrivacy).catch(() => {}); if (!HOSTED) api('/api/about/home').then((a) => setTools(a.tools)).catch((e) => setTools(e)); }, []);
  const share = async (on) => { setError(''); try { setPrivacy(await api('/api/privacy', { method: 'PUT', json: { share: on } })); } catch (e) { setError(e.message); } };
  // The Mac app: follow beta updates (every change, minutes after it's made) or stable ones (what was pushed to
  // everyone), engine_updates.py. Stable unless they turn it on; no row where Ken doesn't update this way.
  const [engineUpdates, setEngineUpdates] = useState(null);
  useEffect(() => { if (!HOSTED) api('/api/engine-update').then(setEngineUpdates).catch(() => {}); }, []);
  const beta = async (on) => { setError(''); try { setEngineUpdates(await api('/api/engine-update', { method: 'PUT', json: { track: on ? 'beta' : 'stable' } })); } catch (e) { setError(e.message); } };
  // Hosted: emails with Ken's scheduled results (the morning brief…), on or off (the site keeps it; off by default with the phone app).
  const [jobEmails, setJobEmails] = useState(null);
  useEffect(() => { if (HOSTED) fetch('/account/emails.json', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : Promise.reject()).then(setJobEmails).catch(() => {}); }, []);
  const emailJobs = async (on) => {
    setError('');
    try { const r = await fetch('/account/emails', { method: 'POST', credentials: 'same-origin', body: new URLSearchParams({ on: on ? '1' : '0' }) }); if (!r.ok) throw new Error(); setJobEmails(await r.json()); toast(on ? "Ken's scheduled results will come by email too." : "No more emails with Ken's scheduled results."); }
    catch { setError("Couldn't change that just now. Try again in a minute."); }
  };
  const row = (icon, title, text, right, body) => html`<div class="conn"><div class="conn-row"><span class="conn-icon">${icon}</span><div class="conn-text"><b>${title}</b><span>${text}</span></div><div class="conn-right">${right}</div></div>${body}</div>`;
  const on = (label) => html`<span class="conn-on"><i></i>${label}</span>`;
  const icon = (d) => html`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d=${d}/></svg>`;
  // One calm page, every section in view, the same in the Mac app and the browser; the parts that only make sense on
  // one of them show only there (HOSTED: plan, apps and Telegram on Ken's site; the Mac: Phone and updates).
  // #/settings/<section> scrolls to that section.
  // Tabs, one section at a time (#/settings/<tab> opens that one). Plan, Apps and Telegram are Ken's site only.
  // Ken's site: the AI and the plan are one tab, "Plan & AI" (what Ken runs on and how much is left are one question
  // when Ken stops). The Mac has no plan, so it keeps its AI tab. Old links (#/settings/ai, /claude, /connect-…) still land.
  const tabsList = HOSTED ? [['plan', 'Plan & AI'], ['apps', 'Apps'], ['phone', 'Phone'], ['account', 'Account']]
    : [['claude', 'AI'], ['apps', 'Apps'], ['phone', 'Phone'], ['tools', 'Tools'], ['account', 'Account']];
  const aiTab = HOSTED ? 'plan' : 'claude';
  const wanted = tab && (tab.startsWith('connect-') || tab === 'claude' || tab === 'plan') ? aiTab : ['privacy', 'appearance', 'general'].includes(tab) ? 'account' : tab;
  const current = wanted === 'feedback' ? 'account' : tabsList.some(([id]) => id === wanted) ? wanted : tabsList[0][0];
  const section = (id, title, body) => id !== (current === aiTab ? 'claude' : current) ? '' : html`<section class="sp-section" id=${'set-' + id}><h2>${title}</h2>${body}</section>`;
  const header = html`<header class="sp-top">
    <button class="sp-brand" title="Back to Ken" onClick=${onClose}><img src="/ken.svg" alt="" width="26" height="26"/>Ken</button>
    <button class="btn primary sm" onClick=${onClose}><span class="flip">${Glyph('arrow')}</span>Back to Ken</button>
  </header><h1 class="sp-title">Settings</h1>`;
  // Wait for Ken to tell us which tabs apply. Keep the same way back while loading.
  if (!Object.keys(meta).length) return html`<div ref=${overlay} tabindex="-1" class="settings-page" role="region" aria-label="Settings"><div class="sp-wrap">${header}<${WaitingForKen}/></div></div>`;
  return html`<div ref=${overlay} tabindex="-1" class="settings-page" role="region" aria-label="Settings"><div class="sp-wrap">
  ${header}
  ${HOSTED && current !== 'apps' && html`<${AppsNote} onGo=${() => { setTab('apps'); setError(''); }}/>`}
  <nav class="sp-tabs" role="tablist" aria-label="Settings" onKeyDown=${moveChoice}>${tabsList.map(([id, label]) => html`<button role="tab" tabindex=${current === id ? 0 : -1} aria-selected=${current === id} class=${current === id ? 'on' : ''} onClick=${() => { setTab(id); setError(''); }}>${label}</button>`)}</nav>
  ${section('claude', 'AI that Ken uses', html`<p class="np-help">${HOSTED ? 'Ken runs on your own Claude or ChatGPT when one is connected, and on Ken AI credits when not or when you pick them.' : 'Ken runs on your Claude or ChatGPT subscription.'}</p>
    <div class="conn-list ai-uses">${(() => {
      // Claude and ChatGPT only ever mean their own subscription; Ken AI credits are their own row (hosted only).
      // The Settings switch controls Home, even when opened from an agent.
      const brain = setup?.backend;
      const own = Object.fromEntries(['claude', 'codex'].map((id) => { const a = setup?.providers?.[id] || {}; return [id, !!a.connected && a.how !== 'included']; }));
      // Ken AI credits are in use when the chat runs on Claude without their own Claude, or they picked credits here.
      // credits_off: their own Claude stopped working; Ken AI credits wait until they pick them.
      const creditsOff = !!setup?.providers?.claude?.credits_off;
      const onCredits = HOSTED && !creditsOff && brain === 'claude' && (!own.claude || setup?.providers?.claude?.use_credits);
      const inUse = onCredits ? 'credits' : own[brain] ? brain : own.claude ? 'claude' : own.codex ? 'codex' : HOSTED && !creditsOff ? 'credits' : '';
      // Hosted: one tap moves between their own account and Ken AI credits, without signing out of anything.
      const use = (id, label) => html`<button class="text-action" onClick=${() => api('/api/setup', { json: { action: 'use', ai: id } }).then((r) => { onConnected(r); toast(`Ken now uses ${label}.`); }).catch((e) => setError(e.message))}>Use ${id === 'credits' ? 'Ken AI credits' : `my own ${label}`}</button>`;
      const name = (id, label) => html`<span class="ai-name">${inUse === id ? html`<i class="ai-dot" aria-hidden="true"></i>` : ''}${label}</span>`;
      const rows = [['claude', 'Claude'], ['codex', 'ChatGPT']].map(([id, label]) => html`<div>${name(id, label)}<span class="ai-state">${own[id] ? `Connected${inUse === id ? ' · in use' : ''}` : 'Not connected'}</span>
        <span class="ai-actions">${HOSTED && own[id] && inUse !== id && use(id, label)}<button class="text-action" onClick=${() => setReconnect(id)}>${own[id] ? 'Reconnect' : `Connect ${label}`}</button>${HOSTED && own[id] && html`<button class="text-action" onClick=${() => api('/api/setup', { json: { action: 'disconnect', backend: id } }).then((r) => { onConnected(r); toast(`${label} disconnected.`); }).catch((e) => setError(e.message))}>Disconnect</button>`}</span>
        ${own[id] && limits && html`<${PlanLimits} windows=${limits[id] || []} label=${label}/>`}</div>`);
      const usage = meta.usage || {};
      if (HOSTED && (usage.credits_left || usage.free)) rows.push(html`<div>${name('credits', 'Ken AI credits')}<span class="ai-state">${usage.credits_left ? `${usage.credits_left} left` : ''}${inUse === 'credits' ? `${usage.credits_left ? ' · ' : ''}in use${setup?.providers?.claude?.credits_until ? ` until ${setup.providers.claude.credits_until}` : ''}` : ''}</span>
        <span class="ai-actions">${inUse !== 'credits' && use('credits', 'Ken AI credits')}${usage.topup_url ? html`<a class="text-action" href=${usage.topup_url}>Add credits</a>` : usage.free && html`<a class="text-action" href="/account/plans">Get more</a>`}</span></div>`);
      // Their own Claude or ChatGPT at its limit: carry on with Ken AI credits until it resets (off unless they turn it on).
      // Shown once their Ken knows the setting (it reports auto_credits); a Ken that hasn't updated yet doesn't.
      const known = typeof setup?.providers?.claude?.auto_credits === 'boolean';
      const auto = !!setup?.providers?.claude?.auto_credits;
      const keepGoing = (on) => api('/api/setup', { json: { action: 'auto-credits', on } }).then((r) => { onConnected(r); toast(on ? 'When your plan hits its limit, Ken keeps going on Ken AI credits.' : 'When your plan hits its limit, Ken stops and tells you.'); }).catch((err) => setError(err.message));
      if (HOSTED && known && (usage.credits_left || usage.free) && (own.claude || own.codex)) rows.push(html`<div class="ai-auto"><span class="ai-name">Keep going on Ken AI credits when your plan hits its limit</span>
        <input class="job-switch" type="checkbox" role="switch" aria-label="Keep going on Ken AI credits when your plan hits its limit" checked=${auto} onChange=${(e) => keepGoing(e.target.checked)}/></div>`);
      return rows;
    })()}</div>
    ${reconnect && html`<${Modal} title=${'Connect ' + (reconnect === 'codex' ? 'ChatGPT' : 'Claude')} className="connect-modal" closeX onClose=${() => setReconnect('')}>
      <${Connect} key=${reconnect} backend=${reconnect} onDone=${(r) => { setReconnect(''); onConnected(r); toast('Account connected.'); }}/><//>`}`)}
  ${HOSTED && current === 'plan' && html`<section class="sp-section" id="set-plan"><h2>Your plan</h2>${meta.usage ? html`<${PlanUsage} usage=${meta.usage} accountUrl=${meta.account_url}/>` : meta.account_url && html`<p class="np-note"><a class="text-action" href="/account/card?back=ken">Plan and billing</a></p>`}</section>`}
  ${section('apps', 'Apps', HOSTED ? html`<${HostedApps}/>` : html`<${MacApps}/>`)}
  ${section('phone', 'Phone', HOSTED ? html`<${HostedPhone}/>`
    : html`<div class="phone-body"><p class="np-help">Text or talk to Ken from anywhere with Telegram. Same Ken, same chat.</p><${PhoneSteps} toast=${toast}/></div><${PhoneAppRow} toast=${toast}/>`)}
  ${section('tools', 'Tools', html`<p class="np-help">What Ken can use on this computer and online.</p>${tools instanceof Error ? html`<p class="np-note">${tools.message}</p>` : tools ? html`<${ToolList} switches=${false} tools=${tools} onAddTool=${onAddTool}/>` : html`<p class="np-note">Loading…</p>`}${!HOSTED && html`<${StickRow} stick=${stick} onStick=${onStick} onSetup=${onStickSetup} toast=${toast}/>`}`)}
  ${section('account', 'Account', html`<div class="tool-list">
    ${me?.signedIn && row(icon('M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0'), me.name || 'Signed in', me.email,
      meta.logout_url && html`<a class="btn sm light" href=${meta.logout_url}>Sign out</a>`)}
    ${row(icon('M12 3a9 9 0 1 0 9 9 7 7 0 0 1-9-9z'), 'Appearance', 'Light, dark, or the same as your computer.',
      html`<div class="segmented" role="radiogroup" aria-label="Appearance" onKeyDown=${moveChoice}>${[['system', 'Auto'], ['light', 'Light'], ['dark', 'Dark']].map(([id, label]) => html`<button role="radio" tabindex=${appearance === id ? 0 : -1} aria-checked=${appearance === id} onClick=${() => window.kenTheme.setPreference(id)}>${label}</button>`)}</div>`)}
    ${jobEmails && row(icon('M3 6h18v12H3zM3 6l9 7 9-7'), 'Email me scheduled results',
      jobEmails.app ? "Like the morning brief. You already get them on the Ken app." : 'Like the morning brief, to your sign-in email.',
      html`<input class="job-switch" type="checkbox" role="switch" aria-label="Email me scheduled results" checked=${jobEmails.on} onChange=${(e) => emailJobs(e.target.checked)}/>`)}
    ${privacy && row(icon('M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z'), 'Share anonymous crash reports and usage',
      html`Helps fix bugs and shows which features get used: counts like “a job ran” and how much AI each one used. Never what you say, your files or your logins. <a class="text-action" href="https://kencomputer.dev/privacy" target="_blank" rel="noopener">Exactly what's sent</a>`,
      html`<input class="job-switch" type="checkbox" role="switch" aria-label="Share anonymous crash reports and usage" checked=${privacy.share} onChange=${(e) => share(e.target.checked)}/>`)}
    ${engineUpdates?.track && row(icon('M13 2 4 14h7l-1 8 9-12h-7z'), 'Beta updates',
      'Get fixes and new things minutes after they’re made, before everyone else. They’re less tried out. Turn it off to go back to the version everyone has.',
      html`<input class="job-switch" type="checkbox" role="switch" aria-label="Beta updates" checked=${engineUpdates.track === 'beta'} onChange=${(e) => beta(e.target.checked)}/>`)}
    ${row(icon('M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-2 2V11.5a9.5 9.5 0 0 1 19 0Z'), 'Send feedback', 'A bug, an idea, something you’d love Ken to do. It goes straight to the people who make Ken.',
      html`<button class="btn sm light" onClick=${() => openReport?.()}>Write</button>`)}
  </div>
  <div class="tool-list off-row">${row(icon('M12 3v9M6.3 6.3a8 8 0 1 0 11.4 0'), 'Turn Ken off', 'Stops everything Ken is doing right now, mid-step. No replies, briefs or jobs until you turn it back on.',
    !offAsk && html`<button class="btn sm off-btn" onClick=${() => setOffAsk(true)}>Turn off</button>`,
    offAsk && html`<div class="off-ask"><p>Your plan, memory and files are kept. Turn Ken on again from the app any time.</p>
      <div class="row np-actions"><button class="btn ghost" onClick=${() => setOffAsk(false)}>Cancel</button><button class="btn danger" onClick=${() => api('/api/power', { json: { on: false } }).then(onClose, (e) => setError(e.message))}>Turn Ken off</button></div></div>`)}</div>
  ${HOSTED && me?.signedIn && html`<div class="tool-list off-row">
  ${HOSTED && me?.signedIn && row(icon('M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13'), 'Delete account', 'Deletes Ken\u2019s computer with its memory, chats and files, and cancels your plan. You\u2019ll be asked to confirm.',
      html`<a class="btn sm danger" href="/account/delete">Delete…</a>`)}
  </div>`}`)}
  ${error && html`<p class="connect-error" role="alert">${error}</p>`}
  <${EngineUpdate}/>
  ${update && html`<footer class="sp-foot"><span class="settings-version">Ken ${update.version} · ${update.ready
      ? html`<button class="text-action" onClick=${() => window.kenDesktop.installUpdate()}>Restart to update to ${update.ready}</button>`
      : html`<button class="text-action" onClick=${() => window.kenDesktop.checkForUpdates()}>Check for updates</button>`}</span></footer>`}
  </div></div>`;
}
// Waiting for Ken's computer (it's waking up or restarting into an update): say so, and never wait forever.
function WaitingForKen() {
  const [secs, setSecs] = useState(0);
  useEffect(() => { const t = setInterval(() => setSecs((n) => n + 1), 1000); return () => clearInterval(t); }, []);
  if (secs < 3) return html`<p class="np-note" role="status">Loading…</p>`;
  if (secs < 45) return html`<p class="np-note" role="status">Ken's computer is waking up. This usually takes under a minute…</p>`;
  return html`<p class="connect-error" role="alert">Ken's computer isn't answering yet.</p><button class="btn primary" onClick=${() => location.reload()}>Try again</button>`;
}
// What's left of the plan, as the service hosting this Ken reports it: one line each (awake time, AI, app actions).
// What used their Ken AI credits this month, by day (the site's /account/credits.json): "Today · Dub · reel · $0.55".
function CreditsUsed() {
  const [used, setUsed] = useState(null);
  const [all, setAll] = useState(false);
  useEffect(() => { fetch('/account/credits.json', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : null).then(setUsed).catch(() => {}); }, []);
  if (!used?.days?.length) return '';
  const rows = used.days.flatMap((d) => d.entries.map((e) => ({ day: d.label, ...e })));
  const shown = all ? rows : rows.slice(0, 3);
  return html`<div class="credits-used"><div class="credits-used-top"><span>Used this month</span><span>${used.total}</span></div>
    ${shown.map((e) => html`<div class="credits-used-row"><span><i>${e.day}</i> · ${e.label}</span><span>${e.usd}</span></div>`)}
    ${rows.length > shown.length && html`<button class="text-action" onClick=${() => setAll(true)}>Show all ${rows.length}</button>`}</div>`;
}

// Where to buy more of one usage line ($10, straight to Stripe), when the site offers it: paid plans only.
const addMoreUrl = (usage, label) => ({ 'Ken AI credits': usage?.topup_url, 'App actions': usage?.actions_url, 'Awake time': usage?.hours_url })[label] || '';
function PlanUsage({ usage, accountUrl }) {
  // Hosted Ken: straight to Stripe's billing page (plan, card, invoices), whose Return comes back to Ken.
  // Hosted Ken: Plan & billing is its own small page on the site (plans, added credits, card and invoices), one tap back.
  const manage = HOSTED ? '/account/plans' : usage.manage_url || accountUrl;
  const share = (l) => { const n = (t) => parseFloat(String(t).replace(/[^0-9.]/g, '')); const v = n(l.left) / n(l.of); return Number.isFinite(v) ? Math.max(0, Math.min(1, v)) : null; };
  return html`<div class="plan-usage">${usage.plan && html`<b>${usage.plan}</b>`}
    ${usage.lines.filter((l) => l.label !== 'Ken AI credits' && !(usage.added && l.label === 'Added credits')).map((l) => { const v = share(l); const more = l.low && addMoreUrl(usage, l.label); return html`<div class=${'meter' + (l.low ? ' low' : '')}><div class="meter-top"><span>${l.label}</span><span>${l.left}${l.of ? ` of ${l.of}` : ''} left</span></div>${v !== null && html`<div class="bar"><i style=${{ width: Math.round(v * 100) + '%' }}></i></div>`}${more && html`<a class="meter-more" href=${more}>Running low · Add more for $10</a>`}</div>`; })}
    ${usage.note && html`<p class="np-note">${usage.note}</p>`}
    <div class="plan-actions">${manage && html`<a class="btn primary" href=${manage}>Plan & billing</a>`}</div>
    ${HOSTED && html`<${CreditsUsed}/>`}</div>`;  // what used the credits, day by day: last, as it grows
}
const HELP_EMAIL = 'help@kencomputer.dev';  // "Anything urgent? Email …" under Send feedback
const FOUNDER_TELEGRAM = 'prasann16';  // "Message the founder on Telegram" under Send feedback; empty hides it
const JOB_NAMES = { 'morning-brief': 'Morning brief', 'nightly-review': 'Nightly review' };
const JOB_HELP = { 'morning-brief': 'What matters today, sent to you each morning.', 'nightly-review': 'Files the day into Ken’s memory and tells you what it saved.' };

// Hosted Ken: files too big for Telegram to pass on, sent here instead (the link Ken replied with in Telegram,
// <site>/send/<token>, which opens #/send/<token>). A whole page, so nothing else gets in the way: pick them all,
// watch them go up, and Ken carries on in Telegram.
function SendBigFile({ token, onClose }) {
  const overlay = usePageOverlay();
  const [info, setInfo] = useState(null), [error, setError] = useState(''), [progress, setProgress] = useState(null), [done, setDone] = useState(false);
  useEffect(() => { api(`/api/telegram-files/${token}`).then(setInfo).catch((e) => setError(e.message)); }, []);
  const files = info?.files?.length ? info.files : info ? [info] : [];
  const nouns = new Set(files.map((f) => /video/.test(f.kind || '') ? 'video' : /recording|voice/.test(f.kind || '') ? 'recording' : 'file'));
  const noun = nouns.size === 1 ? [...nouns][0] : 'file', many = files.length > 1;
  const pick = async (list) => {
    if (!list.length) return;
    setError(''); setProgress(0);
    try {
      const names = await upload('home', list, true, setProgress);
      await api(`/api/telegram-files/${token}`, { json: { files: names } });
      setDone(true);
    } catch (e) { setError(e.message); setProgress(null); }
  };
  const pct = Math.round((progress || 0) * 100);
  return html`<div ref=${overlay} tabindex="-1" class="settings-page send-page" role="region" aria-label="Send files to Ken"><div class="sp-wrap">
    <header class="sp-top"><button class="sp-brand" title="Back to Ken" onClick=${onClose}><img src="/ken.svg" alt="" width="26" height="26"/>Ken</button><button class="btn sm ghost" onClick=${onClose}>Close</button></header>
    ${done ? html`<h1 class="sp-title">Ken has them</h1><p class="np-help">Ken is on it, and will answer you in Telegram.</p><div class="row np-actions"><button class="btn primary" onClick=${onClose}>Done</button></div>`
      : error && !info ? html`<h1 class="sp-title">This link doesn't work</h1><p class="connect-error" role="alert">${error}</p>`
      : !info ? html`<p class="np-note">Loading…</p>`
      : html`<h1 class="sp-title">Send ${many ? `your ${files.length} ${noun}s` : `the ${noun}`} here</h1>
        <p class="np-help">${info.asked ? `Choose ${many ? 'them' : 'it'} here and it reaches Ken at full quality. Ken carries on with it` : `Telegram can't pass on files this big. Choose ${many ? 'them all' : 'it'} here, at full quality, and Ken carries on with what you asked`}${info.caption ? `: “${info.caption}”` : ''}.</p>
        ${files.some((f) => f.name) && html`<ul class="send-list">${files.map((f) => html`<li><span>${f.name}</span><small>${Math.round((f.size || 0) / 1048576)} MB</small></li>`)}</ul>`}
        ${progress === null ? html`<label class="btn primary big-file-pick">Choose ${many ? `the ${noun}s` : `the ${noun}`}<input type="file" multiple hidden onChange=${(e) => pick([...e.target.files])}/></label>`
          : html`<div class="send-progress" role="status"><div class="upload-bar"><span style=${`width:${pct}%`}></span></div><p class="np-note">Sending… ${pct}% · keep this page open until it's done.</p></div>`}
        ${error && html`<p class="connect-error" role="alert">${error}</p>`}`}
  </div></div>`;
}

function RenameProject({ project, onClose, onDone }) {
  const [name, setName] = useState(project.name), [emoji, setEmoji] = useState(project.emoji || ''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const save = async () => { setBusy(true); try { await api(`/api/agents/${project.id}`, { method: 'PATCH', json: { name: name.trim(), ...(emoji.trim() && emoji.trim() !== project.emoji ? { emoji: emoji.trim() } : {}) } }); onDone(); } catch (e) { setError(e.message); setBusy(false); } };
  const enter = (e) => e.key === 'Enter' && name.trim() && !busy && save();
  return html`<${Modal} title="Rename agent" onClose=${onClose}>
    <div class="row rename-row"><label class="np-label rename-emoji">Picture<input class="np-input" value=${emoji} maxlength="8" placeholder="🙂" aria-label="Picture (one emoji)" onInput=${(e) => setEmoji(e.target.value)} onKeyDown=${enter}/></label>
    <label class="np-label" style="flex:1">Name<input class="np-input" autofocus value=${name} onInput=${(e) => setName(e.target.value)} onKeyDown=${enter}/></label></div>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    <div class="row np-actions"><button class="btn ghost" onClick=${onClose}>Cancel</button><button class="btn primary" disabled=${busy || !name.trim()} onClick=${save}>Rename</button></div>
  <//>`;
}

// Keys: named values Ken gets as environment variables, and whole files (a service-account JSON).
// Stored where only you can read them; a value is never shown again, and Ken masks it in chat.
function Keys({ pid, initial }) {
  const [keys, setKeys] = useState(initial || null), [name, setName] = useState(''), [value, setValue] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const base = `/api/agents/${pid}/keys`;
  useEffect(() => { if (!initial) api(base).then(setKeys).catch((e) => setError(e.message)); }, []);
  const act = async (fn) => { setBusy(true); setError(''); try { setKeys(await fn()); return true; } catch (e) { setError(e.message); return false; } finally { setBusy(false); } };
  const add = async () => { if (await act(() => api(`${base}/${encodeURIComponent(name.trim())}`, { method: 'PUT', json: { value } }))) { setName(''); setValue(''); } };
  const addFile = (file) => file && act(() => api(`${base}/${encodeURIComponent(file.name)}?file=1`, { method: 'PUT', body: file }));
  const remove = (k) => act(() => api(`${base}/${encodeURIComponent(k.name)}`, { method: 'DELETE' }));
  return html`<div class="keys">
    ${keys && keys.map((k) => html`<div class="key-row"><code>${k.kind === 'file' ? k.name : '$' + k.name}</code><span>${k.kind === 'file' ? 'file' : '••••••'}</span><button class="text-action" disabled=${busy} onClick=${() => remove(k)}>Remove</button></div>`)}
    ${keys && !keys.length && html`<p class="np-note">No keys yet. When Ken needs a login or API key, it asks you to add it here.</p>`}
    <div class="key-add"><input class="np-input" aria-label="Key name" placeholder="STRIPE_KEY" value=${name} onInput=${(e) => setName(e.target.value.toUpperCase())}/>
      <input class="np-input" aria-label="Key value" type="password" autocomplete="off" placeholder="Paste the value" value=${value} onInput=${(e) => setValue(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && name.trim() && value && !busy && add()}/>
      <button class="btn primary" disabled=${busy || !name.trim() || !value} onClick=${add}>Add</button></div>
    <label class="text-action key-file">Add a file (like a service-account JSON)…<input type="file" hidden onChange=${(e) => { addFile(e.target.files[0]); e.target.value = ''; }}/></label>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
  </div>`;
}

// What an empty chat suggests: three of these at random each time it's opened.
const EXAMPLES = ['Turn my video into reels', 'Find a laptop under $1,000', 'Send me news every morning', 'Plan a weekend trip for me', 'Write a birthday message for my mom', 'Sort out my inbox', 'Draft a reply to a tricky email', 'Make a meal plan for this week', 'Find cheap flights to New York', 'Summarize a PDF for me', 'Remind me to call the bank on Friday', 'Compare phone plans for me', 'Write a post for LinkedIn', 'Make me a beginner workout plan', 'Tell me when a price drops', 'Plan my week', 'Write a cover letter for a job', 'Find gift ideas under $50', 'Turn my notes into a to-do list', 'Make a slide deck from my notes'];
const someExamples = () => [...EXAMPLES].sort(() => Math.random() - 0.5).slice(0, 3);
const TOOL_NAMES = { browser: 'your browser', email: 'Email', calendar: 'Calendar' };

// A project's folder below its page: files and folders, newest first, a page of rows at a time. Pictures show small;
// a folder opens in place; a picture or a text file opens to look at or read; anything else downloads.
const projectFileUrl = (pid, project, path, how = '') => `/api/about/${pid}/project-file/${encodeURIComponent(project)}?path=${encodeURIComponent(path)}${how}`;
const isReadable = (name) => /\.(txt|md|markdown|csv|tsv|json|log|py|js|ts|tsx|jsx|css|html|ya?ml|toml|xml|sh|srt|sql)$/i.test(name);
const isThumbed = (name) => /\.(png|jpe?g|gif|webp|heic)$/i.test(name);
const isViewable = (f) => /\.(png|jpe?g|gif|webp)$/i.test(f.name) && f.size <= 40 * 1024 * 1024;
const fileDay = (ts) => { const d = new Date(ts * 1000), now = new Date(); return d.toDateString() === now.toDateString() ? clock(ts) : d.toLocaleDateString([], d.getFullYear() === now.getFullYear() ? { month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric', year: 'numeric' }); };
function ProjectFiles({ pid, project, sub, onSub, onOpen }) {
  const [list, setList] = useState(null), [error, setError] = useState(''), [busy, setBusy] = useState(false);
  const fetchPage = (offset) => api(`/api/about/${pid}/project-files/${encodeURIComponent(project)}?path=${encodeURIComponent(sub)}&offset=${offset}`);
  useEffect(() => {
    let alive = true;
    setList(null); setError('');
    fetchPage(0).then((r) => alive && setList(r)).catch((e) => alive && setError(e.message));
    return () => { alive = false; };
  }, [pid, project, sub]);
  const more = () => { setBusy(true); fetchPage(list.items.length).then((r) => setList({ ...r, items: [...list.items, ...r.items.filter((x) => !list.items.some((y) => y.path === x.path))] })).catch((e) => setError(e.message)).finally(() => setBusy(false)); };
  const crumbs = sub ? sub.split('/') : [];
  const row = (f) => {
    const inside = html`<span class="pf-pic">${!f.folder && isThumbed(f.name) ? html`<img src=${projectFileUrl(pid, project, f.path, '&thumb=1')} alt="" loading="lazy" onError=${(e) => { e.target.style.display = 'none'; }}/>` : null}${Glyph(f.folder ? 'folder' : 'file')}</span>
      <span class="pf-text"><b>${f.name}</b><small>${f.folder ? 'Folder' : bytes(f.size)} · ${fileDay(f.mtime)}</small></span>
      <span class="pf-go" aria-hidden="true">${f.folder ? '›' : isViewable(f) || isReadable(f.name) ? '' : '↓'}</span>`;
    if (f.folder) return html`<button key=${f.path} class="pf-row" onClick=${() => onSub(f.path)}>${inside}</button>`;
    if (isViewable(f) || isReadable(f.name)) return html`<button key=${f.path} class="pf-row" onClick=${() => onOpen(f)}>${inside}</button>`;
    return html`<a key=${f.path} class="pf-row" href=${projectFileUrl(pid, project, f.path, '&download=1')} download=${f.name}>${inside}</a>`;
  };
  return html`<div class="project-files">
    <div class="pf-head"><h2>Files</h2>${list && list.total > 0 && html`<span>${list.total}${list.capped ? '+' : ''} ${list.total === 1 ? 'item' : 'items'}, newest first</span>`}</div>
    ${crumbs.length > 0 && html`<p class="pf-crumbs"><button class="text-action" onClick=${() => onSub('')}>All files</button>${crumbs.map((c, i) => html`<span> › </span>${i === crumbs.length - 1 ? html`<b>${c}</b>` : html`<button class="text-action" onClick=${() => onSub(crumbs.slice(0, i + 1).join('/'))}>${c}</button>`}`)}</p>`}
    ${error ? html`<p class="connect-error" role="alert">${error}</p>` : !list ? html`<p class="np-note">Loading…</p>` : html`
      ${list.items.length ? list.items.map(row) : html`<p class="np-note">${sub ? 'This folder is empty.' : 'No files yet. What Ken makes for this project is saved here.'}</p>`}
      ${list.more && html`<button class="btn pf-more" disabled=${busy} onClick=${more}>${busy ? 'Loading…' : `Show more (${list.total - list.items.length} left)`}</button>`}
      ${list.capped && !list.more && html`<p class="np-note">This folder holds more than is listed here. Ask Ken for a file by name.</p>`}
      ${list.skipped?.length > 0 && html`<p class="np-note pf-skipped">Not shown: ${list.skipped.join(', ')}</p>`}`}
  </div>`;
}
// One file of a project, opened in place: a picture to look at, a text or Markdown file to read. Read-only.
function ProjectFile({ pid, project, file }) {
  const picture = isViewable(file);
  const [text, setText] = useState(null), [error, setError] = useState('');
  useEffect(() => {
    let alive = true;
    if (!picture) api(projectFileUrl(pid, project, file.path, '&text=1')).then((r) => alive && setText(r)).catch((e) => alive && setError(e.message));
    return () => { alive = false; };
  }, [pid, project, file.path]);
  return html`<p class="np-help project-path">${bytes(file.size)} · ${fileDay(file.mtime)}</p>
    <div class="brain-actions"><a class="text-action" href=${projectFileUrl(pid, project, file.path, '&download=1')} download=${file.name}>Download</a></div>
    ${picture ? html`<div class="pf-view"><img src=${projectFileUrl(pid, project, file.path)} alt=${file.name}/></div>`
      : error ? html`<p class="connect-error" role="alert">${error}</p>`
      : !text ? html`<p class="np-note">Loading…</p>`
      : html`<div class=${'about-context' + (/\.(md|markdown)$/i.test(file.name) ? '' : ' pf-plain')}>${!text.text.trim() ? 'Empty file.' : /\.(md|markdown)$/i.test(file.name) ? page(text.text) : html`<pre>${text.text}</pre>`}</div>
        ${text.cut && html`<p class="np-note">This file is long, so only the start is shown. Download it for the rest.</p>`}`}`;
}

// Tasks: their own to-do list, then what Ken is doing. The to-dos are one file (todo.md beside SOUL.md) that Ken
// edits in the chat too, so every change here answers with the file as it now is, and the card re-reads it while it
// is open. Below them, read-only and only when there is something: background jobs running or waiting, jobs paused at
// a usage limit, and scheduled jobs due today. A line opens that job.
const TODO_MAX = 500;
function Tasks({ tasks, onTasks, openRun, openJob }) {
  const [text, setText] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [edit, setEdit] = useState(null), [showDone, setShowDone] = useState(false);
  const editing = useRef(false); editing.current = !!edit || busy;
  const reload = () => api('/api/tasks').then(onTasks).catch(() => {});
  useEffect(() => { const id = setInterval(() => { if (!editing.current && !document.hidden) reload(); }, 5000); return () => clearInterval(id); }, []);
  const change = async (path, opts) => {
    setBusy(true); setError('');
    try { onTasks(await api(path, opts)); return true; } catch (e) { setError(e.message); reload(); return false; } finally { setBusy(false); }
  };
  const item = (id) => `/api/tasks/todos/${encodeURIComponent(id)}`;
  const add = async (e) => { e.preventDefault(); if (text.trim() && await change('/api/tasks/todos', { json: { text } })) setText(''); };
  const save = async (e) => { e.preventDefault(); if (edit.text.trim() && await change(item(edit.id), { method: 'PATCH', json: { text: edit.text } })) setEdit(null); };
  const row = (it) => edit?.id === it.id
    ? html`<form class="todo-row todo-editing" key=${it.id} onSubmit=${save}>
        <input class="np-input" aria-label="To-do" maxlength=${TODO_MAX} value=${edit.text} onInput=${(e) => setEdit({ ...edit, text: e.target.value })} onKeyDown=${(e) => e.key === 'Escape' && setEdit(null)}/>
        <span class="todo-actions"><button type="button" class="text-action todo-delete" disabled=${busy} onClick=${async () => { if (await change(item(it.id), { method: 'DELETE' })) setEdit(null); }}>Delete</button>
          <button type="button" class="text-action" onClick=${() => setEdit(null)}>Cancel</button><button class="btn sm primary" disabled=${busy || !edit.text.trim()}>Save</button></span>
      </form>`
    : html`<div class=${'todo-row' + (it.done ? ' todo-done' : '')} key=${it.id}>
        <input class="todo-tick" type="checkbox" aria-label=${(it.done ? 'Not done: ' : 'Done: ') + it.text} checked=${it.done} disabled=${busy} onChange=${(e) => change(item(it.id), { method: 'PATCH', json: { done: e.target.checked } })}/>
        <span class="todo-text"><span class="todo-words">${it.text}</span>${it.note && html`<small>${it.note}</small>`}</span>
        <button class="text-action" aria-label=${'Edit: ' + it.text} onClick=${() => setEdit({ id: it.id, text: it.text })}>Edit</button>
      </div>`;
  const runLine = (r) => [r.agent, r.status === 'paused' ? `resumes at ${resumesAt(r.resume_at)}` : r.status === 'queued' ? 'waiting to start' : `running ${elapsed(r)}`, r.status === 'running' && r.activity].filter(Boolean).join(' · ');
  const runs = (title, list) => list?.length > 0 && html`<h3 class="tasks-sub">${title}</h3>
    ${list.map((r) => html`<button class="about-item" key=${r.id} onClick=${() => openRun && openRun(r.id)}><b>${r.title}</b><span>${runLine(r)}</span></button>`)}`;
  const jobName = (j) => (!j.agent && JOB_NAMES[j.name]) || j.name.replace(/-/g, ' ').replace(/^./, (c) => c.toUpperCase());
  return html`<div class="tasks">
    <form class="todo-add" onSubmit=${add}>
      <input class="np-input" aria-label="New to-do" placeholder="Add something to do" maxlength=${TODO_MAX} value=${text} onInput=${(e) => setText(e.target.value)}/>
      <button class="btn primary" disabled=${busy || !text.trim()}>Add</button>
    </form>
    ${(error || tasks.error) && html`<p class="connect-error" role="alert">${error || tasks.error}</p>`}
    ${tasks.open.length ? html`<div class="todo-list">${tasks.open.map(row)}</div>`
      : !tasks.error && html`<p class="np-note todo-empty">${tasks.done_count ? 'Everything is done.' : 'Nothing to do yet: add something here, or tell Ken what you have to do and it keeps the list.'}</p>`}
    ${tasks.open_count > tasks.open.length && html`<p class="np-note">And ${tasks.open_count - tasks.open.length} more in the file.</p>`}
    ${tasks.done_count > 0 && html`<button class="text-action todo-fold" aria-expanded=${showDone} onClick=${() => setShowDone(!showDone)}>${showDone ? 'Hide done' : `Done (${tasks.done_count})`}</button>
      ${showDone && html`<div class="todo-list">${tasks.done.map(row)}</div>`}`}
    ${runs('Running now', tasks.running)}
    ${runs('Paused', tasks.paused)}
    ${tasks.scheduled?.length > 0 && html`<h3 class="tasks-sub">Scheduled today</h3>
      ${tasks.scheduled.map((j) => html`<button class="about-item" key=${(j.agent || '') + ':' + j.name} onClick=${() => openJob(j)}><b>${jobName(j)}</b><span>${[j.time, j.agent_name, (!j.agent && JOB_HELP[j.name]) || j.summary].filter(Boolean).join(' · ')}</span></button>`)}`}
  </div>`;
}

// Ken's Brain: who it is (SOUL.md), its memory notes, keys, skills, jobs and agents. (Apps are in Settings; projects
// and tasks are pages of their own.) A calm overview
// of one line each; open a line to see and edit that part.
// The Mac app's engine and pages update by themselves between app releases (engine_updates.py). Settings says when
// one is running, what it changed, and lets them go back to the version before; it's dropped by itself if it doesn't
// start. Nothing shows while Ken runs exactly what the app came with.
function EngineUpdate() {
  const [s, setS] = useState(null), [open, setOpen] = useState(false), [asked, setAsked] = useState(false), [error, setError] = useState('');
  useEffect(() => { api('/api/engine-update').then(setS).catch(() => {}); }, []);
  if (!s || (!s.update && !s.waiting)) return '';
  const back = () => api('/api/engine-update/back', { method: 'POST' }).then(() => setAsked(true), (e) => setError(e.message));
  return html`<div class="engine-update" role="status">
    ${asked ? html`<span>Going back to the version before. Ken restarts when it's quiet.</span>`
      : s.update ? html`<span>Updated since this app version (update ${s.serial}).</span>
        ${s.notes?.length > 0 && html`<button class="text-action" aria-expanded=${open ? 'true' : 'false'} onClick=${() => setOpen(!open)}>${open ? 'Hide what\u2019s new' : 'What\u2019s new'}</button>`}
        <button class="text-action" onClick=${back}>Go back to the version before</button>`
      : html`<span>An update is ready. Ken starts it when it's quiet.</span>`}
    ${open && s.notes?.length > 0 && html`<ul class="engine-notes">${s.notes.map((n) => html`<li>${n}</li>`)}</ul>`}
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
  </div>`;
}

function About({ pid, onClose, onPreview, page, onAddTool, start, agents, libraryOn }) {
  const [a, setA] = useState(null), [jobs, setJobs] = useState([]), [section, setSection] = useState(start || null);
  const [edit, setEdit] = useState(null), [busy, setBusy] = useState(false), [error, setError] = useState(''), [skill, setSkill] = useState(null);
  const load = () => {
    api(`/api/about/${pid}`).then(setA).catch((e) => setError(e.message));
    api('/api/jobs').then((all) => setJobs(all.filter((j) => (j.agent || 'home') === pid))).catch(() => {});
  };
  useEffect(load, []);
  const save = async (fn) => { setBusy(true); setError(''); try { setA(await fn()); setEdit(null); } catch (e) { setError(e.message); } finally { setBusy(false); } };
  // A note opens formatted to read; Edit turns it into text to change.
  const openNote = (name) => api(`/api/about/${pid}/memory/${encodeURIComponent(name)}`).then((n) => setEdit({ kind: 'note', name, text: n.text, saved: n.text, reading: true })).catch((e) => setError(e.message));
  const noteName = (n) => (n.trim().replace(/[^\w .-]/g, '').replace(/\.md$/i, '') || 'note') + '.md';
  const job = async (j, change) => { try { const all = await api(`/api/jobs/${encodeURIComponent(j.name)}`, { method: 'PATCH', json: { ...change, agent: j.agent } }); setJobs(all.filter((x) => (x.agent || 'home') === pid)); return true; } catch (e) { setError(e.message); return false; } };
  const jobName = (j) => (pid === 'home' && JOB_NAMES[j.name]) || j.name.replace(/-/g, ' ').replace(/^./, (c) => c.toUpperCase());
  const frame = (title, body) => page
    ? html`<div class="knows-page"><div class="knows-inner">${title && html`<h1>${title}</h1>`}${body}</div></div>`
    : html`<${Modal} wide title=${title || `About ${a ? a.name : ''}`} onClose=${edit ? () => setEdit(null) : onClose}>${body}<//>`;
  const back = (to, label) => html`<button class="text-action brain-back" onClick=${to}>‹ ${label}</button>`;
  if (skill) return frame(skill.name, html`<div class="brain-section">${back(() => setSkill(null), 'Skills')}
    ${skill.about && html`<p class="np-help">${skill.about}</p>`}
    <div class="about-context">${skill.text ? doc(skill.text.replace(/\[([^\]]+)\]\((?!https?:)[^)]*\)/g, '$1')) : 'This skill has no main page.'}</div>
    ${skill.parts.length > 0 && html`<p class="np-help skill-parts">Also includes: ${skill.parts.join(', ')}</p>`}</div>`);
  if (edit?.reading) return frame(edit.name.replace(/\.md$/, ''), html`<div class="brain-section">${back(() => setEdit(null), 'Memory')}
    ${!edit.cut && html`<div class="brain-actions"><button class="text-action" onClick=${() => setEdit({ ...edit, reading: false })}>Edit</button></div>`}
    <div class="about-context">${edit.text.trim() ? doc(edit.text) : 'Empty note.'}</div>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}</div>`);
  if (edit) return frame(edit.kind === 'context' ? (pid === 'home' ? 'Who Ken is' : 'Goal and rules') : edit.isNew ? 'New note' : edit.name.replace(/\.md$/, ''), html`
    ${edit.isNew && html`<input class="np-input" placeholder="Note name, like people" value=${edit.name} onInput=${(e) => setEdit({ ...edit, name: e.target.value })}/>`}
    <textarea class="np-input about-editor" aria-label=${edit.kind === 'context' ? (pid === 'home' ? 'Who Ken is' : 'Goal and rules') : 'Note text'} value=${edit.text} onInput=${(e) => setEdit({ ...edit, text: e.target.value })}></textarea>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    <div class="row np-actions">
      ${edit.kind === 'note' && !edit.isNew && html`<button class="btn ghost" style="margin-right:auto" disabled=${busy} onClick=${() => save(() => api(`/api/about/${pid}/memory/${encodeURIComponent(edit.name)}`, { method: 'DELETE' }))}>Delete note</button>`}
      <button class="btn ghost" onClick=${() => setEdit(edit.kind !== 'context' && !edit.isNew ? { ...edit, text: edit.saved, reading: true } : null)}>Cancel</button>
      <button class="btn primary" disabled=${busy || (edit.isNew && !edit.name.trim())} onClick=${() => save(() => edit.kind === 'context'
        ? api(`/api/about/${pid}/context`, { method: 'PUT', json: { text: edit.text } })
        : api(`/api/about/${pid}/memory/${encodeURIComponent(edit.isNew ? noteName(edit.name) : edit.name)}`, { method: 'PUT', json: { text: edit.text } }))}>Save</button>
    </div>`);
  if (!a) return frame(null, html`<p class="np-help">${error || 'Loading…'}</p>`);
  const plain = (t) => t.replace(/^\s*(?:[-*•]|\d+\.)\s+/, '').replace(/[*_`#>]/g, '').trim();  // a list item reads as a sentence
  const firstLine = a.context.split('\n').filter((l) => !/^\s*#/.test(l)).map(plain).find((l) => l && !/^You are\b/.test(l) && !/^\(.*\)$/.test(l)) || 'Nothing yet';
  const count = (n, one) => `${n} ${one}${n === 1 ? '' : 's'}`;
  // Ken's page lists Ken's skills. A bot's page lists only its own (a ready-made Reel editor: video): every bot can use
  // all of Ken's, and listing all of them on each bot read as if they were that bot's (owner, 2026-12-09).
  const kenSkills = a.skills.filter((s) => !s.app);
  const shownSkills = pid === 'home' ? kenSkills : (a.own_skills || []);
  const parts = [
    { key: 'soul', title: pid === 'home' ? 'Who Ken is' : 'Goal and rules', summary: firstLine, action: html`<button class="text-action" onClick=${() => setEdit({ kind: 'context', text: a.context })}>Edit</button>`, body: html`<div class="about-context">${a.context.trim() ? doc(a.context) : 'Nothing yet.'}</div>` },
    { key: 'memory', title: pid === 'home' ? 'What Ken remembers' : 'Memory', summary: a.memory.length ? count(a.memory.length, 'note') : 'Nothing yet', action: html`<button class="text-action" onClick=${() => setEdit({ kind: 'note', isNew: true, name: '', text: '' })}>New note</button>`, body: html`
        ${a.memory.length ? a.memory.map((n) => html`<button class="about-item" onClick=${() => openNote(n.name)}><b>${n.name.replace(/\.md$/, '')}</b><span>${n.about}</span></button>`) : html`<p class="np-note">No notes yet. Ken writes them as it learns about you.</p>`}` },
    { key: 'keys', title: 'Accounts & passwords', summary: a.keys.length ? count(a.keys.length, 'key') : 'None yet', body: html`<${Keys} pid=${pid} initial=${a.keys}/>` },
    // Skills are Ken's, the same in every chat: a bot's page lists them too (it looked as if bots had none, owner
    // 2026-12-09), and they're added or removed on Ken's own page. A Ken not yet updated sends a bot none: no card.
    (pid === 'home' || a.skills.some((s) => !s.app)) && { key: 'skills', title: 'Skills', summary: pid === 'home' ? (kenSkills.map((s) => s.name).join(', ') || 'None yet') : (shownSkills.map((s) => s.name).join(', ') || 'Uses Ken’s skills'), body: html`
        <p class="np-help">${pid === 'home' ? 'Skills teach Ken a specific job, like making videos. To add one, just ask Ken in the chat.' : shownSkills.length ? 'What this bot is made for. It can also use Ken’s other skills when a job needs one.' : 'This bot has no skills of its own. It uses Ken’s skills when a job needs one.'}</p>
        ${shownSkills.map((s) => html`<div class="skill-row"><button class="skill-open" onClick=${() => api(`/api/skills/${encodeURIComponent(s.id)}`).then(setSkill).catch((e) => setError(e.message))}><b>${s.name}</b><span>${s.about}</span></button>${pid === 'home' && html`<button class="text-action" disabled=${busy} onClick=${() => save(() => api(`/api/skills/${encodeURIComponent(s.id)}`, { method: 'DELETE' }).then(() => api(`/api/about/${pid}`)))}>Remove</button>`}</div>`)}
        ${pid !== 'home' && html`<p class="np-help skills-more"><a class="text-action" href="#/brain">See Ken’s skills</a></p>`}` },
    jobs.length > 0 && { key: 'jobs', title: 'Scheduled jobs', summary: jobs.filter((j) => j.on).map((j) => `${jobName(j)} ${j.time}`).join(' · ') || 'All off', body: html`<${JobList} jobs=${jobs} change=${job}/>` },
    // Agents: separate chats with one job each. Their list is a page of its own (#/chats); projects are the first screen.
    pid === 'home' && page && agents && { key: 'agents', title: 'Agents', href: '#/chats', summary: !agents.length ? 'None yet' : agents.length > 3 ? count(agents.length, 'agent') : agents.map((c) => c.name).join(', ') },
    pid === 'home' && page && libraryOn && { key: 'library', title: 'Library', href: '#/library', summary: 'Your photos and videos for Ken to use' },
  ].filter(Boolean);
  const open = parts.find((p) => p.key === section);
  return frame(null, html`
    ${open ? html`<div class="brain-section">${back(() => { setSection(null); load(); }, 'Brain')}<div class="brain-heading"><h2>${open.title}</h2>${open.action}</div>${open.body}</div>`
      : html`${page && html`<h1>${pid === 'home' ? 'Brain' : a.name}</h1>${pid === 'home' && html`<p class="brain-intro">Everything Ken knows and does on its own. Ken keeps this up to date as you talk; you can change anything here.</p>`}`}
        <div class="brain-cards">${parts.map((p) => html`<button class="brain-card" onClick=${() => { if (p.href) location.hash = p.href; else setSection(p.key); }}><b>${p.title}</b><span>${p.summary}</span><i aria-hidden="true">Open ›</i></button>`)}</div>`}
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    ${!page && html`<div class="row np-actions"><button class="btn ghost" onClick=${onClose}>Done</button></div>`}`);
}


// Removing an agent deletes its chat. The files it made are kept (their Library, or Removed chats in Ken's Files)
// unless they tick the box; engine.remove_agent.
// Are you sure: Clear starts the conversation over; memory and files stay (and the toast after it can undo).
function ClearChat({ project, clearing, onClose, onClear }) {
  return html`<${Modal} title=${`Clear ${project.name}?`} onClose=${onClose}>
    <p class="np-help">This starts the conversation over. The messages leave the screen, but ${project.name} keeps its memory and files, and you can undo it right after.</p>
    <div class="row np-actions"><button class="btn ghost" onClick=${onClose}>Cancel</button><button class="btn primary" disabled=${clearing} onClick=${onClear}>Clear</button></div>
  <//>`;
}

function RemoveProject({ project, onClose, onDone }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [files, setFiles] = useState(null), [deleteFiles, setDeleteFiles] = useState(false);
  useEffect(() => { api(`/api/agents/${project.id}/files-size`).then(setFiles).catch(() => setFiles({ count: 0 })); }, [project.id]);
  const remove = async () => { setBusy(true); try { await api(`/api/agents/${project.id}${deleteFiles ? '?files=delete' : ''}`, { method: 'DELETE' }); onDone(); } catch (e) { setError(e.message); setBusy(false); } };
  const some = files?.count > 0;
  return html`<${Modal} title=${`Delete ${project.name}?`} onClose=${onClose}>
    <p class="np-help">This permanently deletes ${project.name}, with its chat, memory, keys and jobs. You can’t undo it.</p>
    ${some && !deleteFiles && html`<p class="np-help">The files it made are kept: they move to ${files.library ? 'your Library' : 'Removed chats in Ken’s Files'}.</p>`}
    ${some && html`<label class="np-check"><input type="checkbox" checked=${deleteFiles} onChange=${(e) => setDeleteFiles(e.target.checked)}/>Also delete its files (${bytes(files.bytes)})</label>`}
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    <div class="row np-actions"><button class="btn ghost" onClick=${onClose}>Cancel</button><button class="btn danger" disabled=${busy || !files} onClick=${remove}>Delete</button></div>
  <//>`;
}

// Ideas for a new agent: five at random each time, so the box shows what's possible without a wall of choices. The third
// word list is who each suits: the welcome's profiles (hosted: /account/profile.json); anyone else sees them all.
const AGENT_IDEAS = [
  ["Marketing", "Run my marketing: grow signups from X and Instagram, draft posts in my voice, and ask me before posting anything.", "founder creator freelancer"],
  ["My business", "Help me grow my business: watch sales and signups, find what holds them back, and send me a short report every morning.", "founder freelancer"],
  ["Personal brand", "Grow my personal brand: draft one post a day in my voice and learn what does well.", "founder creator freelancer job"],
  ["Life admin", "Keep my life admin on track: bills, renewals, appointments and forms. Remind me before anything is due.", "freelancer job student"],
  ["Dating", "Help with my dating: improve my profile and openers. Never message anyone yourself.", "job student"],
  ["Sales", "Follow up my sales leads: keep a list of who I'm talking to, draft the next message for each, and remind me who's gone quiet.", "founder freelancer"],
  ["Research", "Be my researcher: when I give you a topic, dig into it and send me a short brief with sources.", "founder freelancer job student"],
  ["Inbox", "Keep my inbox under control: every morning tell me what needs a reply, and draft the replies for me to approve.", "founder freelancer job"],
  ["Job hunt", "Help me find a job: look for roles that fit me every day, tailor my CV and cover letter, and track where I've applied.", "job student freelancer"],
  ["Fitness", "Be my fitness coach: plan my week's workouts, check in each day, and adjust when I miss one.", "creator job student"],
  ["Meals", "Plan my meals: a week of dinners I'd like, with one shopping list every Sunday.", "job student"],
  ["Money", "Keep an eye on my money: track what I spend each month, flag subscriptions I don't use, and tell me where I can save.", "founder freelancer job student"],
  ["Travel", "Plan my trips: find flights and places to stay, build a day-by-day plan, and keep my bookings in one place.", "creator job freelancer"],
  ["Newsletter", "Write my newsletter: draft one issue a week from what I've been working on, in my voice, for me to edit.", "founder creator freelancer"],
  ["YouTube", "Grow my YouTube channel: find video ideas that are working in my niche, write titles and outlines, and review what did well.", "creator"],
  ["Reels", "Make my reels: turn my talking videos into short clips with captions, and draft the post text.", "creator"],
  ["Customers", "Look after my customers: read new support messages, draft replies, and tell me about problems that keep coming up.", "founder freelancer"],
  ["Competitors", "Watch my competitors: check what they launch, post and charge each week, and tell me what matters.", "founder"],
  ["Learning", "Teach me something: build a plan for the skill I pick, give me one short lesson a day, and quiz me on Fridays.", "job student"],
  ["Language", "Help me learn a language: ten minutes of practice a day, at my level, and correct my mistakes.", "job student"],
  ["Reading", "Be my reading partner: suggest books I'd like, keep my reading list, and send me the key ideas of what I finish.", "founder job student"],
  ["News", "Send me a morning briefing: the few stories in my field worth knowing today, each in two lines.", "founder job"],
  ["Home", "Run my home: a list of repairs and chores, who to call for each, and reminders when things are due.", "job"],
  ["Family", "Keep my family organised: school dates, birthdays, appointments and who's picking up whom.", "job"],
  ["Side project", "Help me ship my side project: break it into small steps, give me one to do each day, and keep me honest.", "founder creator job student"],
  ["Writing", "Be my editor: help me write a little every day, keep my drafts, and tell me plainly what to fix.", "creator student"],
  ["Networking", "Keep me in touch with people: remember who I've met, remind me to follow up, and draft the message.", "founder creator freelancer job"],
  ["Investing", "Follow my investments: track what I hold, send a weekly summary, and flag news about them. Never trade for me.", "founder freelancer job"],
  ["Events", "Plan my event: guest list, venue, timeline and reminders, and draft the invites.", "founder creator"],
  ["Health", "Keep my health on track: appointments, medication reminders and a simple log of how I'm feeling.", "job student"],
];

function NewAgent({ onClose, onCreated, setup }) {
  const backend = setup?.backend || 'claude';  // it thinks with what Ken thinks with; the chat's own menu changes it
  const [name, setName] = useState(''), [job, setJob] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [idea, setIdea] = useState('');  // the name a starting idea filled in, replaced by the next idea but never over theirs
  const [shuffled] = useState(() => [...AGENT_IDEAS].sort(() => Math.random() - 0.5));
  const [profile, setProfile] = useState(() => cached('profile'));  // what they said they do in the welcome (hosted only)
  useEffect(() => { if (HOSTED) fetch('/account/profile.json', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : Promise.reject()).then((r) => { keep('profile', r.profile); setProfile(r.profile); }).catch(() => {}); }, []);
  const mine = profile && profile !== 'other' ? shuffled.filter((i) => i[2].split(' ').includes(profile)) : [];
  const ideas = (mine.length >= 5 ? mine : shuffled).slice(0, 5);
  const useIdea = ([label, text]) => { setJob(text); if (!name || name === idea) { setName(label); setIdea(label); } };
  const ready = job.trim() && !busy && setup?.providers?.[backend]?.connected !== false;
  const create = async () => {
    setBusy(true); setError('');
    try { onCreated(await api('/api/chats', { json: { name: name.trim(), context: job.trim(), backend, setup: true } })); } catch (e) { setError(e.message); setBusy(false); }
  };
  return html`<${Modal} title="New agent" onClose=${onClose}>
    <label class="np-label">Name<input class="np-input" autofocus value=${name} placeholder="Optional" onInput=${(e) => { setName(e.target.value); setIdea(''); }}/></label>
    <label class="np-label">What should it do?<textarea class="np-input" rows="4" value=${job} placeholder="Say it in your own words, or pick an idea below." onInput=${(e) => setJob(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && (e.metaKey || e.ctrlKey) && ready && create()}></textarea></label>
    <div class="agent-ideas" role="group" aria-label="Ideas">${ideas.map((i) => html`<button class=${'chip' + (job === i[1] ? ' on' : '')} onClick=${() => useIdea(i)}>${i[0]}</button>`)}</div>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    <div class="row np-actions"><button class="btn ghost" onClick=${onClose}>Cancel</button><button class="btn primary" disabled=${!ready} onClick=${create}>${busy ? 'Creating…' : 'Create agent'}</button></div>
  <//>`;
}

// The last look at each chat and at setup, kept in this browser so opening Ken shows them at once (then refreshed from
// Ken). Only the newest messages; the site clears it when they sign out.
const CACHE_MESSAGES = 40;
// What was kept, or null. The chat list only comes back as a list: a bad copy kept once never breaks the page again
// on every load.
const LISTS = new Set(['chats']);
const cached = (key) => {
  try {
    const v = JSON.parse(localStorage.getItem('ken-cache:' + key) || 'null');
    return LISTS.has(key) && !Array.isArray(v) ? null : v;
  } catch { return null; }
};
const keep = (key, value) => { try { localStorage.setItem('ken-cache:' + key, JSON.stringify(value)); } catch {} };
STORED_VIDEO = !!cached('library-on');
// Ken opens on Home once there is a project to show there; until then on the chat, where Ken says hello. Decided
// before anything is drawn, from what this browser saw last time.
if (location.hash === '' && cached('has-projects')) location.replace('#/home');
// The Ken stick: a small button-and-speaker device that talks to this computer. It is set up from Settings → Tools
// (StickRow) and nowhere else: nothing about it shows up uninvited. This is the one set-up window. The engine does
// the work (stick_setup.py) and says where it is.
const StickPicture = () => html`<svg class="stick-picture" viewBox="0 0 220 212" role="img" aria-label="The stick, with the small button low on its left side marked">
  <rect x="76" y="14" width="92" height="184" rx="16" fill="var(--card)" stroke="var(--ink)" stroke-width="2.5"/>
  <rect x="91" y="30" width="62" height="96" rx="6" fill="var(--well)" stroke="var(--line-strong)" stroke-width="1.5"/>
  <rect x="100" y="140" width="44" height="34" rx="9" fill="none" stroke="var(--line-strong)" stroke-width="2"/>
  <rect x="112" y="198" width="20" height="6" rx="2" fill="var(--line-strong)"/>
  <rect x="68" y="150" width="9" height="24" rx="3.5" fill="var(--recording)"/>
  <circle class="stick-ring" cx="72" cy="162" r="17" fill="none" stroke="var(--recording)" stroke-width="2"/>
  <path d="M14 162h32m-9-7l9 7-9 7" fill="none" stroke="var(--recording)" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
</svg>`;
function StickSetup({ stick, onClose }) {
  const step = stick.setup?.step || 'idle', st = stick.setup || {};
  const [name, setName] = useState(''), [password, setPassword] = useState(''), [error, setError] = useState(''), [sent, setSent] = useState(false);
  const act = (json) => { setError(''); setSent(true); return api('/api/stick', { json }).catch((e) => setError(e.message)).finally(() => setSent(false)); };
  useEffect(() => { if (step === 'wifi' && !name) setName(st.name || st.names?.[0] || ''); }, [step]);
  // Opened from Settings: set-up starts by itself, now if a stick is plugged in, or the moment one is. Once only:
  // when a set-up that ran is over and the stick is unplugged, the window closes rather than starting again.
  const begun = useRef(false), ran = useRef(false);
  useEffect(() => {
    if (step !== 'idle') ran.current = true;
    else if (ran.current) onClose();
    if (!begun.current && stick.usb && ['idle', 'failed'].includes(step)) act({ do: 'setup' });
    if (stick.usb || step !== 'idle') begun.current = true;
  }, [step, stick.usb]);
  const join = () => name.trim() && !sent && act({ do: 'wifi', name: name.trim(), password });
  const later = () => { api('/api/stick', { json: { do: 'later' } }).catch(() => {}); onClose(); };  // stop asking about this stick until it's plugged in again
  const working = (text, more) => html`<div class="stick-working"><span class="stick-dot"/><p>${text}</p></div>${more}`;
  const body = step === 'hold' ? html`<${StickPicture}/>
      <p class="stick-lead">${st.again ? 'It isn’t ready yet. Hold the small button a little longer, about two seconds, until the green light blinks.' : 'One thing to do by hand: hold the small button low on the stick’s left side until its green light blinks, then let go.'}</p>
      <div class="row np-actions"><button class="btn ghost" onClick=${later}>Not now</button><button class="btn primary" disabled=${sent} onClick=${() => act({ do: 'setup' })}>It’s blinking</button></div>`
    : step === 'writing' ? working(st.percent ? 'Putting Ken on your stick…' : 'Looking at your stick…', html`${st.percent > 0 && html`<div class="stick-bar"><i style=${`width:${st.percent}%`}/></div>`}<p class="np-note">About half a minute. Keep it plugged in.</p>`)
    : step === 'starting' ? working('Starting your stick…', st.press && html`<p class="np-note">If its screen stays dark, press the small side button once.</p>`)
    : step === 'wifi' ? html`<p class="stick-lead">${st.problem || 'Which Wi-Fi should your stick use? Pick the one this computer is on.'}</p>
      <label class="np-label">Wi-Fi name<input class="np-input" list="stick-wifi" value=${name} autocomplete="off" spellcheck="false" onInput=${(e) => setName(e.target.value)}/></label>
      <datalist id="stick-wifi">${(st.names || []).map((n) => html`<option value=${n}/>`)}</datalist>
      <label class="np-label">Password<input class="np-input" type="password" autofocus value=${password} autocomplete="off" onInput=${(e) => setPassword(e.target.value)} onKeyDown=${(e) => e.key === 'Enter' && join()}/></label>
      <p class="np-note">The password goes to your stick and nowhere else. Ken doesn’t keep it.</p>
      <div class="row np-actions"><button class="btn ghost" onClick=${later}>Not now</button><button class="btn primary" disabled=${sent || !name.trim()} onClick=${join}>Connect</button></div>`
    : step === 'joining' ? working(st.name ? `Joining ${st.name}…` : 'Connecting your stick to this computer…', html`<p class="np-note">Up to half a minute. Keep it plugged in.</p>`)
    : step === 'done' ? html`<p class="stick-lead">Your stick is ready. Unplug it, hold the big button, talk, and let go. Ken answers out loud, and it’s all in your chat.</p>
      <p class="np-note">It works wherever it’s on the same Wi-Fi as this computer, while Ken is running.</p>
      <div class="row np-actions"><button class="btn primary" onClick=${onClose}>Done</button></div>`
    : step === 'failed' ? html`<p class="stick-lead">${st.problem}</p>
      <div class="row np-actions"><button class="btn ghost" onClick=${later}>Close</button><button class="btn primary" disabled=${sent} onClick=${() => act({ do: 'setup' })}>Try again</button></div>`
    : !stick.usb ? html`<p class="stick-lead">Plug your stick into this computer with its USB cable.</p>
      <p class="np-note">Set-up starts by itself when it’s plugged in.</p>
      <div class="row np-actions"><button class="btn ghost" onClick=${onClose}>Not now</button></div>`
    : working('Looking at your stick…');
  return html`<${Modal} title="Set up your stick" className="stick-setup" closeX onClose=${onClose}>${body}${error && html`<p class="connect-error" role="alert">${error}</p>`}<//>`;
}
// In Settings → Tools, always there on a Mac: the one place a stick is set up. Before: a line and Set up. During, with
// the window closed: the way back to it. After: when it was last heard from, and the way to remove it.
function StickRow({ stick, onStick, onSetup, toast }) {
  useEffect(() => { api('/api/stick').then((r) => r && 'usb' in r && onStick(r)).catch(() => {}); }, []);
  if (!stick) return '';
  const going = !['idle', 'done', 'failed'].includes(stick.setup?.step || 'idle');
  const seen = stick.heard_from?.at, ago = seen ? Math.max(0, Math.round((Date.now() / 1000 - seen) / 60)) : null;
  const text = going ? 'Setting up…'
    : !stick.paired ? 'Talk to Ken through it. Plug it into this computer by USB, then set it up.'
    : stick.problem || (seen ? `Heard from ${ago < 1 ? 'just now' : ago < 60 ? `${ago} min ago` : 'a while ago'}${stick.heard_from.battery >= 0 ? ` · battery ${stick.heard_from.battery}%` : ''}` : 'Set up. Hold its button and talk.');
  return html`<div class="conn stick-row"><div class="conn-row"><span class="conn-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="2" width="10" height="20" rx="3"/><rect x="10" y="14" width="4" height="4" rx="1"/></svg></span>
    <div class="conn-text"><b>Ken stick</b><span>${text}</span></div>
    <div class="conn-right">${going ? html`<button class="text-action" onClick=${onSetup}>Show</button>`
      : !stick.paired ? html`<button class="text-action" onClick=${onSetup}>Set up</button>`
      : html`<button class="text-action" onClick=${() => confirm('Remove the stick from this computer? It stops working until you set it up again.') && api('/api/stick', { json: { do: 'forget' } }).then((r) => { onStick(r); toast('Stick removed.'); }).catch((e) => toast(e.message))}>Remove</button>`}</div></div></div>`;
}

// The Ken phone app using this Mac's Ken instead of one in the cloud (phone_door.py). Off until switched on here. A phone
// gets in by pairing once with a code from this screen; the list shows every paired phone, each with Remove.
// The setup steps are for someone who has never heard of Tailscale: open while this Mac lacks it (or says something is
// wrong with it) and no phone is paired, one line to open them otherwise.
const TAILSCALE_URL = 'https://tailscale.com/download';
function PhoneAppRow({ toast }) {
  const [door, setDoor] = useState(null), [busy, setBusy] = useState(false), [error, setError] = useState(''), [steps, setSteps] = useState(null);
  useEffect(() => {
    api('/api/phone-door').then(setDoor).catch(() => {});
    const live = (e) => setDoor(e.detail);
    window.addEventListener('ken-phone-door', live);
    return () => window.removeEventListener('ken-phone-door', live);
  }, []);
  if (!door || !('on' in door)) return '';
  const ask = (json, done) => { setBusy(true); setError(''); return api('/api/phone-door', { json }).then((r) => { setDoor(r); done && done(r); }).catch((e) => setError(e.message)).finally(() => setBusy(false)); };
  const when = (at) => { const min = Math.max(0, Math.round((Date.now() / 1000 - at) / 60)); return min < 2 ? 'just now' : min < 60 ? `${min} min ago` : min < 48 * 60 ? `${Math.round(min / 60)} h ago` : `${Math.round(min / 1440)} days ago`; };
  const turn = (on) => on ? ask({ do: 'on' }, (r) => r.problem ? null : toast('On. Now pair your phone.'))
    : (!door.phones.length || confirm('Turn this off? Every paired phone is removed and has to be paired again.')) && ask({ do: 'off' }, () => toast('Off. No phone can reach this Mac.'));
  const text = door.problem || (door.listening ? 'On. Only phones you pair here get in, through your own Tailscale network, never the open internet.'
    : 'Use the Ken app on your phone with the Ken on this Mac, instead of one in the cloud. Needs Tailscale on this Mac and on the phone.');
  const guide = steps ?? (!door.phones.length && (!door.tailscale || !!door.problem));
  return html`<div class="conn phone-app"><div class="conn-row"><span class="conn-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="2" width="10" height="20" rx="2.5"/><path d="M11 18.5h2"/></svg></span>
    <div class="conn-text"><b>Ken app on your phone</b><span>${text}</span>${error && html`<span class="phone-app-error">${error}</span>`}</div>
    <div class="conn-right"><input class="job-switch" type="checkbox" role="switch" aria-label="Let the Ken phone app use this Mac" checked=${door.on} disabled=${busy} onChange=${(e) => turn(e.target.checked)}/></div></div>
    <div class="phone-app-guide"><button class="text-action" aria-expanded=${guide} onClick=${() => setSteps(!guide)}>${guide ? 'Hide setup steps' : 'New to Tailscale? See how to set up'}</button>
      ${guide && html`<p>Tailscale is a free app that lets your phone reach your Mac privately, from anywhere.</p>
      <ol><li>Install Tailscale on this Mac and on your phone. <a href=${TAILSCALE_URL} target="_blank" rel="noopener">Get Tailscale</a></li>
        <li>Sign in with the same account on both, and leave it switched on.</li>
        <li>Turn on “Ken app on your phone” here, press Pair a phone, and scan the code with your phone.</li></ol>`}</div>
    ${door.listening && html`<div class="conn-list phone-app-list">
      ${door.phones.map((p) => html`<div class="phone-app-phone" key=${p.id}><span><b>${p.name}</b><i>Paired ${when(p.paired)} · last used ${when(p.seen)}</i></span>
        <button class="text-action" disabled=${busy} onClick=${() => confirm(`Remove ${p.name}? It is cut off at once and has to be paired again.`) && ask({ do: 'remove', id: p.id }, () => toast(`${p.name} removed.`))}>Remove</button></div>`)}
      <div class="phone-app-actions"><button class="btn sm" disabled=${busy} onClick=${() => ask({ do: 'pair' })}>Pair a phone</button>
        ${door.phones.length > 1 && html`<button class="text-action" disabled=${busy} onClick=${() => confirm('Remove every phone?') && ask({ do: 'remove-all' }, () => toast('Every phone removed.'))}>Remove all</button>`}</div></div>`}
    ${door.pairing && html`<${Modal} title="Pair a phone" className="phone-app-pair" closeX onClose=${() => ask({ do: 'cancel' })}>
      <p class="np-help">Scan this with your phone's camera. Or in the Ken app: Settings → Account → Ken runs on → My Mac, and type the address and code.</p>
      <p class="np-help">The phone needs <a href=${TAILSCALE_URL} target="_blank" rel="noopener">Tailscale</a> (free), switched on and signed in to the same account as this Mac.</p>
      ${door.pairing.qr && html`<div class="tg-qr" dangerouslySetInnerHTML=${{ __html: door.pairing.qr }}></div>`}
      <dl class="phone-app-code"><dt>Address</dt><dd>${door.address}</dd><dt>Code</dt><dd class="code">${door.pairing.code}</dd></dl>
      <p class="np-note">The code works once and for 10 minutes. Only show it to a phone that is yours.</p><//>`}</div>`;
}

// ------------------------------------------------------------------ Home, Projects, Tasks: the pages around the chat
// Ken runs their projects, so the project is what the screens are built around. The sidebar (a bar of tabs at the foot
// of a phone) goes Home, Chat, Tasks, Projects, Brain. Home is the front page: what Ken is doing now, the yes-or-no
// questions that wait on them, and each project with its number. Agents still work as before; their list is in Brain.
const NAV = [['home', 'Home', '#/home'], ['chat', 'Chat', '#/'], ['tasks', 'Tasks', '#/tasks'], ['projects', 'Projects', '#/projects'], ['brain', 'Brain', '#/brain']];
const NAV_ICON = {
  home: 'M3.5 10.5 12 3.5l8.5 7V20a.5.5 0 0 1-.5.5h-5v-6h-6v6H4a.5.5 0 0 1-.5-.5v-9.5Z',
  chat: 'M4 5.5h16v11h-9l-4.5 3.5v-3.5H4v-11Z',
  projects: 'M4 4h6.5v6.5H4zM13.5 4H20v6.5h-6.5zM4 13.5h6.5V20H4zM13.5 13.5H20V20h-6.5z',
  tasks: 'M5 4h14a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm3.5 8.5 2.5 2.5 4.5-5',
  brain: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-6 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  library: 'M4 5h16v14H4zM4 16l5-5 4 4 2-2 5 5',
};
const NavIcon = (name) => html`<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${NAV_ICON[name]}/></svg>`;
// `at`: the tab that is open. `counts`: a small number beside a tab. `dots`: a tab with something unread behind it.
function SideNav({ at, counts = {}, dots = {}, onSettings, onReport, libraryOn, libData, libShow }) {
  return html`<aside class="chat-list side side-nav" aria-label="Ken">
    <div class="chat-list-head"><a class="side-home" href="#/home" title="Home"><img class="ken-mark" src="/ken.svg" alt=""/><b>Ken</b></a></div>
    <nav class="nav-rows" aria-label="Pages">${NAV.map(([id, label, href]) => html`<a key=${id} class=${'nav-row' + (at === id ? ' sel' : '')} href=${href} aria-current=${at === id ? 'page' : undefined}>${NavIcon(id)}<span>${label}</span>${counts[id] > 0 ? html`<small>${counts[id]}</small>` : dots[id] ? html`<i class="chat-unread" aria-label="Unread"></i>` : null}</a>`)}
      ${libraryOn && html`<a class=${'nav-row' + (at === 'library' ? ' sel' : '')} href="#/library" aria-current=${at === 'library' ? 'page' : undefined}>${NavIcon('library')}<span>Library</span></a>`}</nav>
    ${at === 'library' ? html`<${LibraryNav} lib=${libData} show=${libShow}/>` : html`<div class="nav-space"></div>`}
    <div class="chat-list-foot"><button class="settings-link side-settings" onClick=${onSettings}>${Glyph('settings')}Settings</button>${onReport && html`<button class="report-link" aria-label="Report a problem" title="Report a problem" onClick=${onReport}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 21V4M5 4h11l-2 4 2 4H5"/></svg></button>`}</div>
  </aside>`;
}
// The same tabs at the foot of a phone.
function TabBar({ at, dots = {} }) {
  return html`<nav class="tabbar narrow-only" aria-label="Pages">${NAV.map(([id, label, href]) => html`<a key=${id} class=${at === id ? 'sel' : ''} href=${href} aria-current=${at === id ? 'page' : undefined}>${NavIcon(id)}${dots[id] && html`<i class="chat-unread"></i>`}<span>${label}</span></a>`)}</nav>`;
}
// The bar over a page that is not a chat: the sidebar's button, whether Ken can be reached, Settings on a phone.
function PageTop({ sideHidden, onSide, status, onRetry, onSettings }) {
  return html`<header class="chat-top page-top">
    ${onSide && html`<${SideToggle} hidden=${sideHidden} onToggle=${onSide}/>`}
    ${status && html`<span class="ken-status" role="status"><i></i>${status}${onRetry && html` · <button class="text-action" onClick=${onRetry}>Try again</button>`}</span>`}
    <div class="chat-tools narrow-only"><button class="icon-btn" aria-label="Settings" title="Settings" onClick=${onSettings}>${Glyph('settings')}</button></div>
  </header>`;
}

// A project's number: the newest reading, and which way it went since the one before. `good` is null when it did not
// move or there is nothing to compare with; a falling number is the good one when the project says so.
const readingDay = (iso) => new Date(iso + 'T12:00:00').toLocaleDateString([], { month: 'short', day: 'numeric' });
const trendOf = (number) => {
  const all = number?.readings || [], last = all[all.length - 1], before = all[all.length - 2];
  if (!last) return { last: null };
  if (!before) return { last, first: true, good: null };
  const change = last.value - before.value;
  return { last, before, change, good: change === 0 ? null : (change < 0) === !!number.lower };
};
const trendClass = (t) => t.good === true ? ' is-good' : t.good === false ? ' is-bad' : '';
const roundish = (n) => String(Math.round(Math.abs(n) * 100) / 100);
// The line of a number over time, drawn to fill its box. Days set the spacing, so a gap in the readings shows.
const linePoints = (readings, w, h, pad) => {
  const t = readings.map((r) => Date.parse(r.date + 'T12:00:00')), v = readings.map((r) => r.value);
  const t0 = Math.min(...t), t1 = Math.max(...t), v0 = Math.min(...v), v1 = Math.max(...v);
  return readings.map((r, i) => [t1 === t0 ? w - pad : pad + (t[i] - t0) / (t1 - t0) * (w - 2 * pad), v1 === v0 ? h / 2 : h - pad - (v[i] - v0) / (v1 - v0) * (h - 2 * pad)]);
};
function Spark({ number }) {
  const all = number.readings, pts = linePoints(all, 56, 24, 3), end = pts[pts.length - 1];
  return html`<svg class="spark" viewBox="0 0 56 24" preserveAspectRatio="none" aria-hidden="true">
    <polyline points=${pts.map((q) => q.map((n) => n.toFixed(1)).join(',')).join(' ')}/>
    <path class="spark-dot" d=${`M${end[0].toFixed(1)} ${end[1].toFixed(1)}h0`}/></svg>`;
}
// A project as a card: its name, its number with the small line of it over time, and what the number counts. A
// project with no number yet shows a dash. Nothing else: the rest is one tap in.
function ProjectCard({ p }) {
  const t = trendOf(p.number);
  return html`<a class="project-card" href=${'#/projects/' + encodeURIComponent(p.id)}>
    <b>${p.name}</b>
    ${t.last ? html`<span class="pc-now"><strong>${t.last.shown}</strong>${p.number.readings.length > 1 && html`<${Spark} number=${p.number}/>`}</span><span class="pc-label">${p.number.label}</span>`
      : html`<span class="pc-now"><i class="pc-none" aria-label="No number yet"></i></span>`}
  </a>`;
}
// Nothing here yet: one plain line on how a project starts, and the way to the chat.
const NoProjects = () => html`<div class="no-projects">
  <b>No projects yet</b>
  <p>Tell Ken what you are working on, like a product, a client or a trip. It starts a project for it and keeps track of how it is going.</p>
  <a class="btn primary" href="#/">Tell Ken</a>
</div>`;
const todayLine = () => new Date().toLocaleDateString([], { weekday: 'long', month: 'short', day: 'numeric' });

// A decision: a to-do Ken wrote because it is waiting on their yes or no. It is an ordinary line of the to-do list that
// starts "Yes/no:" ("- [ ] Yes/no: Merge the free trial fix? (added Jan 2)"); what follows is the question. Anything
// else on the list is something they do themselves, and lives in Tasks.
const decisionOf = (it) => it.text.match(/^yes\s*(?:\/|or)\s*no\s*:\s*(\S.*)$/i)?.[1] || null;
const answerText = (yes, question) => `${yes ? 'Yes' : 'No'} to "${question}"`;

// Home: what Ken is doing now (one row a job), the yes-or-no questions waiting on them (three at most), and their
// projects. Yes or No sends that answer to Ken's chat as their reply, then ticks the line.
const HOME_DECISIONS = 3, HOME_PROJECTS = 8;
function Home({ front, onFront, openRun }) {
  const [, setNow] = useState(0), [error, setError] = useState(''), [busy, setBusy] = useState('');
  useEffect(() => { const id = setInterval(() => setNow((n) => n + 1), 30000); return () => clearInterval(id); }, []);  // "12m" keeps counting
  const tasks = front?.tasks, projects = front?.projects;
  const doing = [...(tasks?.running || []), ...(tasks?.paused || [])];
  const asks = (tasks?.open || []).map((it) => ({ ...it, question: decisionOf(it) })).filter((it) => it.question);
  const answer = async (it, yes) => {
    if (busy) return;
    setBusy(it.id); setError('');
    try {
      await api('/api/chats/home/messages', { json: { text: answerText(yes, it.question), files: [], client_id: crypto.randomUUID() }, timeout: 15000 });
      onFront({ ...front, tasks: await api(`/api/tasks/todos/${encodeURIComponent(it.id)}`, { method: 'PATCH', json: { done: true } }) });
    } catch (e) { setError(e.message); } finally { setBusy(''); }
  };
  return html`<div class="knows-page"><div class="front">
    <header class="front-head"><h1>Home</h1><span>${todayLine()}</span></header>
    ${!front ? html`<p class="np-help">Loading…</p>` : html`<div class="front-cols">
      <section class="front-side">
        <div class="now-rows" aria-label="Ken is doing now">
          ${doing.length ? doing.map((r) => html`<button class="front-card now-row" key=${r.id} onClick=${() => openRun(r.id)}>
              <i class=${'now-dot' + (r.status === 'running' ? ' on' : '')}></i><b>${r.title}</b><em>${r.status === 'paused' ? 'Paused' : r.status === 'queued' ? 'Waiting' : elapsed(r)}</em></button>`)
            : html`<div class="front-card now-row idle"><i class="now-dot"></i><b>Nothing running</b></div>`}
        </div>
        ${asks.length > 0 && html`<div class="front-card asks" aria-label="Waiting on you">
          <h2>Waiting on you<small>${asks.length}</small></h2>
          ${asks.slice(0, HOME_DECISIONS).map((it) => html`<div class="ask-row" key=${it.id}>
              <b>${it.question}</b>
              <button class="btn sm" disabled=${!!busy} aria-label=${'No: ' + it.question} onClick=${() => answer(it, false)}>No</button>
              <button class="btn sm primary" disabled=${!!busy} aria-label=${'Yes: ' + it.question} onClick=${() => answer(it, true)}>Yes</button></div>`)}
          ${error && html`<p class="connect-error" role="alert">${error}</p>`}
        </div>`}
      </section>
      <section class="front-main" aria-label="Projects">
        <h2 class="front-label">Projects${projects?.length > HOME_PROJECTS && html`<a href="#/projects">All ${projects.length} ›</a>`}</h2>
        ${projects?.length ? html`<div class="project-grid">${projects.slice(0, HOME_PROJECTS).map((p) => html`<${ProjectCard} key=${p.id} p=${p}/>`)}</div>` : html`<${NoProjects}/>`}
      </section>
    </div>`}
  </div></div>`;
}

// Projects: every project, each with its number.
function Projects({ front }) {
  const projects = front?.projects;
  return html`<div class="knows-page"><div class="front">
    <header class="front-head"><h1>Projects</h1>${projects?.length > 0 && html`<span>${projects.length}</span>`}</header>
    ${!front ? html`<p class="np-help">Loading…</p>` : projects.length ? html`<div class="project-grid">${projects.map((p) => html`<${ProjectCard} key=${p.id} p=${p}/>`)}</div>` : html`<${NoProjects}/>`}
  </div></div>`;
}

// One project: its number over time, what Ken changed and did, then its page (the README, to read and edit) and files.
function NumberChart({ number }) {
  const all = number.readings, t = trendOf(number);
  const W = 600, H = 150, pts = linePoints(all, W, H, 10), path = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
  // The days under the line: the first, the last, and the day halfway between them (the line is spaced by days).
  const iso = (ms) => new Date(ms).toISOString().slice(0, 10), t0 = Date.parse(all[0].date + 'T12:00:00Z'), t1 = Date.parse(t.last.date + 'T12:00:00Z');
  const days = t1 - t0 > 2 * 86400000 ? [all[0].date, iso((t0 + t1) / 2), t.last.date] : [...new Set([all[0].date, t.last.date])];
  return html`<div class=${'number-card' + trendClass(t)}>
    <span class="nc-label">${number.label || 'Its number'}</span>
    <div class="nc-now"><strong>${t.last.shown}</strong>${t.first ? html`<small>First reading, ${readingDay(t.last.date)}</small>` : html`<small class="nc-chip">${t.change > 0 ? '▲ ' : t.change < 0 ? '▼ ' : ''}${t.change === 0 ? 'No change' : roundish(t.change)} since ${readingDay(t.before.date)}</small>`}</div>
    ${all.length > 1 && html`<svg class="nc-chart" viewBox=${`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label=${`${number.label || 'Number'}: ${all.length} readings, ${readingDay(all[0].date)} to ${readingDay(t.last.date)}`}>
        <path class="nc-area" d=${`${path} L${pts[pts.length - 1][0].toFixed(1)} ${H} L${pts[0][0].toFixed(1)} ${H} Z`}/><path class="nc-line" d=${path}/></svg>
      <div class="nc-days">${days.map((d) => html`<span>${readingDay(d)}</span>`)}</div>`}
  </div>`;
}
const PAGE_FOLD = 1500;  // a page longer than this opens folded: the number and what Ken did come first
function ProjectPage({ id, openRun }) {
  const [p, setP] = useState(null), [error, setError] = useState(''), [text, setText] = useState(null), [busy, setBusy] = useState(false);
  const [sub, setSub] = useState(''), [file, setFile] = useState(null), [whole, setWhole] = useState(false);
  const url = `/api/about/home/projects/${encodeURIComponent(id)}`;
  const load = () => api(url).then((r) => { setP(r); setError(''); }).catch((e) => setError(e.message));
  useEffect(() => { setP(null); setText(null); setFile(null); setSub(''); setWhole(false); load(); }, [id]);
  const save = async () => { setBusy(true); try { await api(url, { method: 'PUT', json: { text } }); setText(null); await load(); } catch (e) { setError(e.message); } finally { setBusy(false); } };
  const frame = (body) => html`<div class="knows-page"><div class="knows-inner project-page">${body}</div></div>`;
  if (!p) return frame(html`<a class="text-action brain-back" href="#/projects">‹ Projects</a><p class="np-help">${error ? 'This project could not be opened. It may no longer be on the list.' : 'Loading…'}</p>`);
  if (file) return frame(html`<button class="text-action brain-back" onClick=${() => setFile(null)}>‹ ${p.name}</button><h1>${file.name}</h1><${ProjectFile} pid="home" project=${id} file=${file}/>`);
  if (text !== null) return frame(html`<h1>${p.name}</h1>
    <textarea class="np-input about-editor" aria-label="Project page" value=${text} onInput=${(e) => setText(e.target.value)}></textarea>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}
    <div class="row np-actions"><button class="btn ghost" onClick=${() => { setText(null); setError(''); }}>Cancel</button><button class="btn primary" disabled=${busy} onClick=${save}>Save</button></div>`);
  const readings = p.number?.readings || [], changed = readings.filter((r) => r.note).reverse().slice(0, 6);
  const long = p.text.length > PAGE_FOLD;
  return frame(html`<a class="text-action brain-back" href="#/projects">‹ Projects</a>
    <h1>${p.name}</h1>
    ${readings.length ? html`<${NumberChart} number=${p.number}/>`
      : html`<div class="number-card none"><span class="nc-label">${p.number?.label || 'Its number'}</span><p>No reading yet. Ken adds one when it next works on this project, or ask it in <a href="#/">Chat</a> which number to keep.</p></div>`}
    ${changed.length > 0 && html`<h2 class="front-label">What Ken changed</h2>
      <div class="front-card dated">${changed.map((r) => html`<div class="front-row" key=${r.date}><time>${readingDay(r.date)}</time><span><b>${r.note}</b></span></div>`)}</div>`}
    ${p.did?.length > 0 && html`<h2 class="front-label">What Ken did</h2>
      <div class="front-card dated">${p.did.map((r) => html`<button class="front-row" key=${r.id} onClick=${() => openRun(r.id)}><time>${new Date(r.ts * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' })}</time><span><b>${r.title}</b>${['running', 'queued', 'paused', 'failed', 'stopped'].includes(r.status) && html`<small>${{ running: 'Working on it now', queued: 'Waiting to start', paused: 'Paused', failed: 'Did not finish', stopped: 'Stopped' }[r.status]}</small>`}</span></button>`)}</div>`}
    <div class="brain-heading project-page-head"><h2 class="front-label">Its page</h2>${!p.cut && html`<button class="text-action" onClick=${() => setText(p.text)}>Edit</button>`}</div>
    <div class=${'about-context' + (long && !whole ? ' folded' : '')}>${p.text.trim() ? doc(p.text) : 'No page yet. Ken writes it when it next works on this.'}</div>
    ${long && html`<button class="text-action page-fold" aria-expanded=${whole} onClick=${() => setWhole(!whole)}>${whole ? 'Show less' : 'Show the whole page'}</button>`}
    ${p.cut && html`<p class="np-note">This page is very long, so only the start is shown. To change it, ask Ken.</p>`}
    <${ProjectFiles} key=${id} pid="home" project=${id} sub=${sub} onSub=${setSub} onOpen=${setFile}/>
    ${error && html`<p class="connect-error" role="alert">${error}</p>`}`);
}

// Tasks, as a page of its own: their to-do list, then what Ken is doing (the Tasks list above).
function TasksPage({ front, onFront, openRun }) {
  const tasks = front?.tasks;
  return html`<div class="knows-page"><div class="knows-inner"><h1>Tasks</h1><p class="brain-intro">What you have to do yourself, then what Ken is working on.</p>
    ${tasks && Array.isArray(tasks.open) ? html`<${Tasks} tasks=${tasks} onTasks=${(t) => onFront({ ...front, tasks: t })} openRun=${openRun} openJob=${(j) => { location.hash = j.agent ? chatHref(j.agent, true) : '#/brain/jobs'; }}/>` : html`<p class="np-help">Loading…</p>`}
  </div></div>`;
}

function App() {
  const [route, setRoute] = useState(parseHash());
  const [stick, setStick] = useState(null), [stickOpen, setStickOpen] = useState(false);  // the Ken stick on this Mac's USB (StickSetup)
  useEffect(() => { api('/api/stick').then((r) => r && 'usb' in r && setStick(r)).catch(() => {}); }, []);
  const [today, setToday] = useState(null);
  const [chat, setChat] = useState(() => { const pid = parseHash().pid || 'home', c = cached('chat:' + pid); return c && c.pid === pid ? { ...c, cached: true, busy: false } : null; });
  useEffect(() => { if (chat && !chat.cached) keep('chat:' + chat.pid, { pid: chat.pid, name: chat.name, cleared_at: chat.cleared_at, messages: chat.messages.slice(-CACHE_MESSAGES) }); }, [chat]);
  const [stream, setStream] = useState({});
  const [activity, setActivity] = useState({});
  const [meta, setMeta] = useState({});
  // Their Library (hosted, while it's tried out): the site says whether it's on for them.
  const [libraryOn, setLibraryOn] = useState(() => !!cached('library-on'));
  const [libData, setLibData] = useState(() => cached('library'));
  // Their apps need the one-time move to Ken's own connections, or reconnecting after it (the site: appsmcp.ts
  // appsStatus): a bar over the chat until it's done. Hidden for the day with Later. Asked again on coming back.
  const [appsNote, setAppsNote] = useState(null);
  const checkApps = () => { if (meta.hosted) fetch('/account/apps/status.json', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : null).then((s) => setAppsNote(s && (s.upgrade || s.reconnect?.length) ? s : null)).catch(() => {}); };
  useEffect(() => { checkApps(); const back = () => { if (!document.hidden) checkApps(); }; document.addEventListener('visibilitychange', back); window.addEventListener('hashchange', back); return () => { document.removeEventListener('visibilitychange', back); window.removeEventListener('hashchange', back); }; }, [meta.hosted]);
  const appsLater = (() => { try { return localStorage.getItem('apps-bar-later') === new Date().toDateString(); } catch { return false; } })();
  useEffect(() => { if (!meta.hosted) return; fetch(LIB + 'list', { credentials: 'same-origin' }).then(async (r) => { STORED_VIDEO = r.ok; setLibraryOn(r.ok); keep('library-on', r.ok); if (r.ok) { const l = await r.json(); indexLibrary(l); setLibData(l); } }).catch(() => {}); }, [meta.hosted]);
  const [library, setLibrary] = useState([]);
  const [runId, setRunId] = useState(null);
  const [tick, setTick] = useState(0);
  // What Home, Projects, Tasks and the counts beside the tabs show: their to-dos and Ken's jobs (/api/tasks) and their
  // projects, each with its number. Read again when something happens (the live line) or a page opens, at most every 3 s,
  // and never on a timer. A Ken not yet updated has no /api/projects: its list comes from Brain's, without numbers.
  const [front, setFront] = useState(() => cached('front'));
  const frontAt = useRef(0), frontTimer = useRef(null);
  const loadFront = () => {
    frontAt.current = Date.now();
    Promise.all([api('/api/tasks'), api('/api/projects').catch(() => api('/api/about/home').then((a) => a.projects || []))])
      .then(([tasks, projects]) => { const f = { tasks, projects }; setFront(f); keep('front', f); keep('has-projects', projects.length > 0); }).catch(() => {});
  };
  const [choices,setChoices]=useState(null);
  const [model,setModel]=useState(null);
  const [modelCatalog,setModelCatalog]=useState({});
  const loadModelCatalog=()=>api('/api/models').then(setModelCatalog).catch(()=>{});
  const runtimeVersion=useRef(0);
  const [changingBrain,setChangingBrain]=useState(false);
  // Each chat's model as last seen, so the top bar shows it at once when a chat opens (no blink while Ken answers).
  const seenModels=useRef(cached('models')||{});
  const loadModel=async()=>{const target=pidRef.current, version=++runtimeVersion.current;try{const r=await api(`/api/chats/${target}/runtime`);seenModels.current={...seenModels.current,[target]:r};keep('models',seenModels.current);if(pidRef.current===target && version===runtimeVersion.current)setModel({pid:target,...r});}catch(e){toast(e.message);}};
  const changeRuntime=async(change)=>{
    if(changingBrain)return;
    const target=pidRef.current; ++runtimeVersion.current; setChangingBrain(true);
    try{await api(`/api/chats/${target}/runtime`,{method:'PUT',json:{backend:model.backend,...change},timeout:60000});if(change.ai){toast(`Ken now uses ${change.ai==='credits'?'Ken AI credits':'your own Claude'}.`);api('/api/setup').then(setSetup).catch(()=>{});}if(pidRef.current===target){setChoices(null);await loadModel();warm(target);}}
    catch(e){toast(e.message);}finally{setChangingBrain(false);}
  };
  const [awake,setAwake]=useState(null);
  const [setup,setSetup]=useState(() => cached('setup'));
  useEffect(() => { if (setup) keep('setup', setup); }, [setup]);
  const [chats,setChats]=useState(() => cached('chats') || []);
  useEffect(() => { keep('chats', chats); }, [chats]);
  const [newProject,setNewProject]=useState(false);
  const [projectDialog,setProjectDialog]=useState(null); // {kind:'rename'|'remove', project}
  const [connections,setConnections]=useState(false), [bigFile, setBigFile] = useState('');
  // Telegram linked (Ken in the cloud: the site knows; the Mac: its phone step), for the phone in the chat header.
  const [hostedPhone, setHostedPhone] = useState(null);
  const checkPhone = () => HOSTED && fetch('/account/telegram/status.json', { credentials: 'same-origin' }).then((r) => r.ok ? r.json() : Promise.reject())
    .then((r) => setHostedPhone(!!r.phone)).catch(() => {});
  useEffect(() => {
    if (!meta.hosted) return;  // known once Ken's meta is in
    checkPhone(); const back = () => { if (!location.hash.startsWith('#/settings')) checkPhone(); };
    window.addEventListener('hashchange', back); return () => window.removeEventListener('hashchange', back);
  }, [meta.hosted]);
  const phoneLinked = HOSTED ? hostedPhone : setup ? setup.phone === 'done' : null;
  const closeSettings = () => { if (history.state?.kenSettingsFrom) history.back(); else location.hash = '#/'; };
  // Voice mode: only where the site Ken is hosted on offers it, with minutes left this month (/voice/status).
  const [talk, setTalk] = useState(null), [talking, setTalking] = useState(false);
  const checkTalk = () => voiceStatus().then(setTalk);
  const [projectMeta,setProjectMeta]=useState(null);
  const loadProjectMeta=(id)=>{ if(id==='home'){setProjectMeta(null);return;} api(`/api/agents/${id}`).then((v)=>setProjectMeta(v.agent)).catch(()=>setProjectMeta(null)); };
  const refreshChats=()=>api('/api/chats', { list: true }).then(setChats).catch(()=>{});
  // ⋯ and right-click on a project: a native menu in the Mac app.
  const projectMenu=async(picked,id)=>{
    const native=window.kenDesktop;
    const project=chats.find((c)=>c.id===id) || (id==='home' ? {id,name:'Ken'} : null); if(!project)return;
    const choice=typeof picked==='string' ? picked : await native.popupMenu([...[{id:'open',label:'Open in Finder'}],{id:'keys',label:'About, keys and tools…'},{id:'rename',label:'Rename…'},...[{id:'folder',label:'Code or info folder…'}],{separator:true},{id:'remove',label:'Remove from Ken…'}]);
    if(choice==='open'){ const v=await api(`/api/agents/${id}`); native.openFolder(v.agent.workdir); }
    if(choice==='keys')setProjectDialog({kind:'keys',project});
    if(choice==='rename')setProjectDialog({kind:'rename',project});
    if(choice==='remove'||choice==='delete')setProjectDialog({kind:'remove',project});
    if(choice==='edit')location.hash=chatHref(id,true);
    if(choice==='clear')askClear(id);
    if(choice==='folder'){ const path=await native.pickFolder(); if(!path)return;
      try{ await api(`/api/agents/${id}`,{method:'PATCH',json:{path}}); toast(`${project.name} now knows its job is in ${path.replace(/^\/Users\/[^/]+/,'~')}.`); if(id===pid)loadProjectMeta(id); }catch(err){toast(err.message);} }
  };
  // Unread: a chat whose last message is newer than when it was last open.
  const seen=()=>{try{return JSON.parse(localStorage.getItem('ken-seen')||'{}');}catch{return {};}};
  const [seenAt,setSeenAt]=useState(seen);
  // The sidebar hidden or shown (wide screens): the button at the left of the chat's top bar, or ⌘B / Ctrl+B.
  const [sideHidden, setSideHidden] = useState(sideHiddenSaved);
  const toggleSide = () => setSideHidden((h) => { try { localStorage.setItem('ken-side-hidden', h ? '0' : '1'); } catch {} return !h; });
  useEffect(() => {
    const key = (e) => {
      const mod = SIDE_KEY === '⌘B' ? e.metaKey && !e.ctrlKey : e.ctrlKey && !e.metaKey;
      if (!mod || e.altKey || e.shiftKey || e.repeat || (e.key || '').toLowerCase() !== 'b' || innerWidth <= 760 || location.hash.startsWith('#/library')) return;
      e.preventDefault(); toggleSide();
    };
    addEventListener('keydown', key); return () => removeEventListener('keydown', key);
  }, []);
  // A "Check for Updates…" the user asked for (Ken menu, menu-bar icon, Settings) answers with a
  // quiet toast; a downloaded update shows a bar with Restart now until it's installed.
  const [updateFailed,setUpdateFailed]=useState(null), [updateReady,setUpdateReady]=useState(null); const [restarting,setRestarting]=useState(false);
  useEffect(()=>{
    const native=window.kenDesktop; if(!native?.onUpdateState)return;
    native.updateFailed?.().then((s)=>{if(s)setUpdateFailed(s);}).catch(()=>{});
    native.updateStatus?.().then((s)=>{if(s?.ready)setUpdateReady(s.ready);}).catch(()=>{});
    return native.onUpdateState((s)=>{
      if(s.state==='channel'){setUpdateReady(null);setUpdateFailed(null);}
      if(s.state==='failed'){setUpdateFailed(s);setUpdateReady(null);}
      if(s.state==='ready')setUpdateReady(s.version);
      if(s.state==='restarting')setRestarting(true);
      if(s.state==='none')toast(`You’re up to date (${s.version}).`);
      if(s.state==='downloading')toast(`Ken ${s.version} is available. Downloading it now…`);
      if(s.state==='busy')toast('Ken is in the middle of something. It’ll restart into the update when it’s done.');
      if(s.state==='error')toast('Couldn’t check for updates. Try again later.');
    });
  },[]);
  // Whether an AI account is connected decides the first screen (Connect, or the chat), so nothing else shows until
  // it's known. If the check fails, the chat shows anyway and says what's wrong itself: never a stuck blank screen.
  const [setupFailed, setSetupFailed] = useState(false);
  const loadSetup=()=>api('/api/setup').then((r)=>{setSetup(r);setSetupFailed(false);}).catch(()=>{setSetupFailed(true);setTimeout(loadSetup,3000);});
  useEffect(()=>{loadSetup();},[]);
  // Poll while something is still getting ready (sign-in elsewhere, the voice model download).
  useEffect(()=>{if(!setup || (setup.connected && setup.voice.state!=='downloading'))return;const t=setInterval(loadSetup,2000);return()=>clearInterval(t);},[setup?.connected,setup?.voice?.state]);
  const loadAwake=()=>api('/api/command',{json:{text:'/awake'}}).then((r)=>setAwake(r.awake)).catch(()=>{});
  const [preview, setPreview] = useState(null);
  const [draft, setDraft] = useState(null);
  const [outbox, setOutbox] = useState([]);
  const [clearing, setClearing] = useState(false);
  const received = useRef(new Set());
  const inFlight = useRef(new Set());
  const generation = useRef(0);
  const [toastMsg, setToastMsg] = useState('');
  const [toastAction, setToastAction] = useState(null);  // one small button in the toast (Undo after Clear); any other toast drops it
  const [online, setOnline] = useState(false);
  // Only mention the connection if it stays down; quick reconnects pass unnoticed.
  const [offline, setOffline] = useState(false);
  const everOnline = useRef(false); if (online) everOnline.current = true;
  const live = useRef(false); live.current = online;  // the live line is up: no need to keep asking
  const loadedAt = useRef(0);
  useEffect(() => { if (online) { setOffline(false); return; } const t = setTimeout(() => setOffline(true), everOnline.current ? 1200 : 8000); return () => clearTimeout(t); }, [online]);
  // ...and if it stays down, say so plainly with a way out instead of reconnecting forever.
  const [lost, setLost] = useState(false);
  const [reconnecting, setReconnecting] = useState(false), loadFailingSince = useRef(0);
  const ownAI = !!setup && Object.values(setup.providers || {}).some((p) => p.connected && p.how !== 'included');
  useEffect(() => { if (online) { setLost(false); return; } const t = setTimeout(() => setLost(true), 20000); return () => clearTimeout(t); }, [online]);
  const [loadError, setLoadError] = useState('');
  const pid = route.pid || 'home';
  const pidRef = useRef(pid); pidRef.current = pid;
  const warm = (target) => api(`/api/chats/${target}/warm`, {json:{}}).catch(()=>{});
  useEffect(()=>{warm(pid);},[pid]);
  const toast = useCallback((m, action = null) => { setToastMsg(m); setToastAction(action); }, []);
  notify = toast;
  const [reporting, setReporting] = useState(false);
  openReport = () => setReporting(true);
  const [docFile, setDocFile] = useState(null);
  showDoc = setDocFile;
  useEffect(() => { if (!toastMsg) return; const t = setTimeout(() => setToastMsg(''), Math.max(toastAction ? 10000 : 6000, String(toastMsg).length * 70) + 2000 * (String(toastMsg).split('\n').length - 1)); return () => clearTimeout(t); }, [toastMsg]);
  const remember = (messages) => {
    for (const m of messages) if (m.client_id) received.current.add(m.client_id);
    setOutbox((all) => all.filter((m) => !received.current.has(m.client_id)));
  };
  const accept = (message) => {
    if (!message) return;
    generation.current++;
    remember([message]);
    if (message.project === pidRef.current) setChat((c) => c && c.pid === message.project
      ? { ...c, messages: c.messages.some((m) => m.id === message.id) ? c.messages : [...c.messages, message].sort((a,b) => a.id-b.id) }
      : c);
  };
  const load = useCallback(({extras = true} = {}) => {
    loadedAt.current = Date.now();
    const current = pidRef.current, version = ++generation.current;
    // Chat never waits on a filesystem scan or dashboard data.
    api(`/api/chats/${current}`).then((conversation) => {
      if (pidRef.current === current && generation.current === version) {
        remember(conversation.messages); setChat({ pid: current, ...conversation }); setLoadError(''); setReconnecting(false); loadFailingSince.current = 0;
      }
    }).catch((e) => {
      if (pidRef.current !== current || generation.current !== version) return;
      // Ken's computer waking up or restarting into an update answers with errors for a little while: keep trying
      // quietly ("Reconnecting…") for about a minute before saying Ken can't be reached.
      const failing = Date.now() - (loadFailingSince.current ||= Date.now());
      if (failing < 60000) { if (failing > 8000) setReconnecting(true); setTimeout(() => load({ extras }), 3000); return; }
      setReconnecting(false); setLoadError(e.message);
    });
    api('/api/chats', { list: true }).then(setChats).catch(() => {});
    if(extras){api('/api/today').then(setToday).catch(() => {});api('/api/library', { list: true }).then(setLibrary).catch(() => {});}
  }, []);
  const loadMeta = () => api('/api/meta').then((m) => {
    HOSTED = !!m.hosted; HOSTED_BROWSER = !!m.browser; setMeta(m);
    if (HOSTED) document.documentElement.dataset.hosted = '';  // Ken in the cloud (the look is the same everywhere: theme.css)
    if (HOSTED && !window.kenDesktop) checkTalk();
    // In the cloud Ken's clock starts on UTC: use this browser's time zone until they say otherwise.
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (m.hosted && !m.timezone && zone) api('/api/command', { json: { text: '/timezone ' + zone } }).catch(() => {});
  }).catch(() => setTimeout(loadMeta, 3000));  // Ken waking or restarting: ask again until it answers (Settings waits on this)
  useEffect(() => {
    // #/settings/ai (the button in Ken's emails about AI credits), #/settings/apps, #/settings/phone: Settings, on that tab.
    const settingsLink = () => {
      const open = location.hash.match(/^#\/settings(?:\/([a-z-]+))?$/);
      setConnections(open ? (open[1] === 'ai' ? 'claude' : open[1] || 'start') : false);
      // #/send/<token>: a file too big for Telegram, sent here instead (SendBigFile).
      const big = location.hash.match(/^#\/send\/([0-9a-f]{24})$/);
      if (big) { history.replaceState(null, '', '#/'); setBigFile(big[1]); }
      return !!open;
    };
    // Settings covers the current agent, Brain or chat list without replacing it with Home.
    const onHash = () => {
      if (settingsLink()) api('/api/setup').then(setSetup).catch(() => {}); // Refresh Home's AI choice.
      else setRoute(parseHash());
    };
    addEventListener('hashchange', onHash); if (!settingsLink()) setRoute(parseHash());  // the address may have moved while the page was starting
    if (window.kenDesktop) document.documentElement.dataset.desktop = window.kenDesktop.platform;
    loadMeta(); loadModel(); loadModelCatalog(); loadAwake();
    // In the cloud, Ken's computer stays awake while anything talks to it, and awake time counts against the plan:
    // a tab left in the background stops asking after a few minutes (see the events socket below).
    // The live line (/api/events) brings every message and change the moment it happens, so asking again is only
    // for when it's down (every 15 seconds), plus a slow look every 5 minutes for anything that changed without a
    // word. Asking every 15 seconds regardless was ~98% of all requests to the site (2026-11-12).
    const refresh = setInterval(() => { if (!idleTab() && (!live.current || Date.now() - loadedAt.current > 300000)) load(); }, 15000);
    const plan = setInterval(() => { if (!idleTab() && HOSTED) loadMeta(); }, 300000);
    return () => { removeEventListener('hashchange', onHash); clearInterval(refresh); clearInterval(plan); };
  }, []);
  useEffect(() => {
    // Another chat: show its last look at once (if this browser has one) while it loads.
    setChat((c) => { if (c && c.pid === pid) return c; const k = cached('chat:' + pid); return k && k.pid === pid ? { ...k, cached: true, busy: false } : c; });
    setModel(seenModels.current[pid] ? { pid, ...seenModels.current[pid] } : null); loadModel(); load(); loadProjectMeta(pid);
  }, [pid]);
  useEffect(() => {
    let ws, timer, pending, closed = false, rev = null, retry = 0, resting = false, hiddenTimer, heard = Date.now();
    // Chats Ken is answering right now, with when it started: their tab keeps listening. Forgotten when the line drops
    // (a "done" sent while it was down, or Ken restarting mid-reply, never arrives) and after REPLY_MS whatever happens,
    // so a tab left open can't keep the computer awake for hours waiting for a reply that isn't coming.
    const busy = new Map(), REPLY_MS = 10 * 60000;
    const answering = () => { for (const [p, since] of busy) if (Date.now() - since > REPLY_MS) busy.delete(p); return busy.size > 0; };
    const refresh = () => { clearTimeout(pending); pending = setTimeout(() => { load(); setTick((t) => t + 1); }, 100); };
    const connect = () => {
      ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/api/events'); heard = Date.now();
      ws.onopen = () => { setOnline(true); retry = 0; refresh(); };
      ws.onmessage = (e) => {
        heard = Date.now();
        const ev = JSON.parse(e.data), project = ev.project;
        if (ev.type === 'ping') return;
        if (ev.type === 'hello') { if (rev === null) rev = ev.rev; else if (ev.rev !== rev) location.reload(); return; }
        if (ev.type === 'stick') { setStick(ev); return; }
        if (ev.type === 'phone-door') { window.dispatchEvent(new window.CustomEvent('ken-phone-door', { detail: ev })); return; }
        if (ev.type === 'ken.power') { setMeta((m) => ({ ...m, off: !ev.on })); return; }
        if (ev.type === 'coffee') { setAwake(ev.awake); window.kenDesktop?.coffeeChanged?.(); return; }
        if (ev.type === 'chat.runtime') { if(project===pidRef.current)loadModel(); return; }
        if (ev.type === 'chat.delta') { setStream((s) => ({ ...s, [project]: ev.text })); return; }
        if (ev.type === 'chat.tool') { setActivity((a) => ({ ...a, [project]: ev.text })); return; }
        if (ev.type === 'chat.queued') { setChat((c) => c && c.pid === project ? { ...c, queued: ev.ids } : c); return; }
        if (ev.type === 'chat.busy') {
          generation.current++;
          if (ev.busy) busy.set(project, Date.now()); else busy.delete(project);
          setChat((c) => c && c.pid === project ? { ...c, busy: ev.busy } : c);
          if (!ev.busy) { setStream((s) => ({ ...s, [project]: '' })); setActivity((a) => ({ ...a, [project]: '' })); }
          return;
        }
        if (ev.type === 'message') {
          accept(ev);
          if (ev.role === 'ken') { setStream((s) => ({ ...s, [project]: '' })); setActivity((a) => ({ ...a, [project]: '' })); }
          if(ev.role==='you')return;
        }
        if (ev.type === 'chat.reset') {
          generation.current++;
          setStream((s) => ({ ...s, [project]: '' })); setActivity((a) => ({ ...a, [project]: '' }));
        }
        refresh();
      };
      ws.onclose = () => { setOnline(false); busy.clear(); if (!closed && !resting) timer = setTimeout(connect, Math.min(8000, 500 * 2 ** retry++)); };
    };
    connect();
    // Ken pings every 20 seconds: a line that's gone quiet for 50 was cut on the way without a close, so start again.
    const watchdog = setInterval(() => { if (!closed && !resting && ws && ws.readyState === WebSocket.OPEN && Date.now() - heard > 50000) { const dead = ws; dead.onclose = null; dead.close(); setOnline(false); connect(); } }, 10000);
    // Ken in the cloud: hang up after 3 minutes in the background, or 5 untouched on screen (unless Ken is answering),
    // so its computer can sleep; pick up again, and catch up, the moment they're back.
    const rest = () => { if (resting) return; resting = true; clearTimeout(timer); if (ws) ws.close(); };
    const wake = () => { napping = false; if (resting && !document.hidden) { resting = false; retry = 0; connect(); loadMeta(); load(); } };
    const visibility = () => {
      if (!HOSTED) return;
      clearTimeout(hiddenTimer);
      if (document.hidden) hiddenTimer = setTimeout(rest, 180000);
      else { lastTouch = Date.now(); wake(); }
    };
    const touched = () => { lastTouch = Date.now(); if (napping) wake(); };
    const TOUCH = ['pointerdown', 'keydown', 'wheel', 'touchstart', 'focus'];
    let moved = 0;
    const mousemove = () => { const now = Date.now(); if (now - moved > 5000) { moved = now; touched(); } };
    TOUCH.forEach((t) => addEventListener(t, touched, { passive: true, capture: true }));
    addEventListener('mousemove', mousemove, { passive: true });
    const idleCheck = setInterval(() => {
      if (HOSTED && !napping && !answering() && Date.now() - lastTouch > IDLE_MS) { napping = true; rest(); }
    }, 30000);
    document.addEventListener('visibilitychange', visibility);
    return () => { closed = true; clearInterval(watchdog); clearInterval(idleCheck); clearTimeout(timer); clearTimeout(pending); clearTimeout(hiddenTimer); document.removeEventListener('visibilitychange', visibility);
      TOUCH.forEach((t) => removeEventListener(t, touched, { capture: true })); removeEventListener('mousemove', mousemove); if (ws) ws.close(); };
  }, []);
  const send = async (text, files, retryId, target = pid, library) => {
    if (!retryId && !files.length && !library && await command(text)) return;
    const client_id = retryId || crypto.randomUUID();
    if (inFlight.current.has(client_id)) return;
    inFlight.current.add(client_id);
    const optimistic = { id: client_id, client_id, ts: Date.now()/1000, project: target, role: 'you', text, files, ...(library ? { library } : {}), delivery: 'sending' };
    setOutbox((all) => [...all.filter((m) => m.client_id !== client_id), optimistic]);
    try {
      const result = await api(`/api/chats/${target}/messages`, { json: { text, files, client_id, ...(library ? { library } : {}) }, timeout: 15000 });
      if (result.message) accept(result.message);
      else setOutbox((all) => all.map((m) => m.client_id === client_id ? { ...m, delivery: 'accepted' } : m));
      load({extras:false});
    } catch (e) {
      if (!received.current.has(client_id)) {
        setOutbox((all) => all.map((m) => m.client_id === client_id ? { ...m, delivery: 'failed' } : m));
        throw new Error('Message not confirmed. Use Retry beside it to send again.');
      }
    } finally { inFlight.current.delete(client_id); }
  };
  const voiceDrafts = () => {try{return JSON.parse(sessionStorage.getItem('ken-voice-outbox')||'{}');}catch{return {};}};
  const saveVoiceDraft = (id,data) => {const saved=voiceDrafts();if(data)saved[id]=data;else delete saved[id];sessionStorage.setItem('ken-voice-outbox',JSON.stringify(saved));};
  // `attached`: the files and Library photos that were in the message box, going with the note as one message.
  const sendVoice = (blob, peaks=[], seconds=0, attached={}, restore=null) => {
    const target=restore?.project||pid, id=restore?.id||crypto.randomUUID(), audio={blob,peaks:waveformPeaks(peaks),seconds,url:URL.createObjectURL(blob),name:restore?.name||null,transcript:restore?.transcript??null};
    const extra=attached.files||[], library=attached.library?.length?attached.library:undefined;
    const persist=()=>{if(audio.name)saveVoiceDraft(id,{id,project:target,name:audio.name,peaks:audio.peaks,seconds:audio.seconds,transcript:audio.transcript,files:extra,library});};
    const retryVoice = async () => {
      if(inFlight.current.has(id))return;
      inFlight.current.add(id);
      const note={id,client_id:id,ts:Date.now()/1000,project:target,role:'you',text:audio.transcript||'',files:audio.name?[audio.name,...extra]:extra,...(library?{library}:{}),audio,retryVoice,delivery:'listening'};
      setOutbox(all=>[...all.filter(m=>m.client_id!==id),note]);
      try {
        // Saving a recording and listening to it are independent. Start both now.
        const results=await Promise.allSettled([
          (async()=>{
            if(!audio.name){const file=new File([blob],`voice-${id}.webm`,{type:blob.type});audio.name=(await upload(target,[file],true))[0];if(!audio.name)throw new Error('Couldn’t save this recording. Try again.');}
            persist();setOutbox(all=>all.map(m=>m.client_id===id?{...m,files:[audio.name,...extra]}:m));
          })(),
          (async()=>{
            if(audio.transcript===null){const result=await api('/api/voice',{body:blob,timeout:690000});if(!result.text)throw new Error('No speech detected');audio.transcript=result.text;persist();}
            setOutbox(all=>all.map(m=>m.client_id===id?{...m,text:audio.transcript}:m));
          })(),
        ]);
        for(const result of results)if(result.status==='rejected')throw result.reason;
        const result=await api(`/api/chats/${target}/messages`,{json:{text:audio.transcript,files:[audio.name,...extra],client_id:id,voice:{seconds:audio.seconds,peaks:audio.peaks},...(library?{library}:{})},timeout:15000});
        accept(result.message);load({extras:false});saveVoiceDraft(id,null);
      } catch(e) {
        if(!received.current.has(id))setOutbox(all=>all.map(m=>m.client_id===id?{...m,delivery:'voice-failed',voiceError:e.message}:m));
      } finally {inFlight.current.delete(id);}
    };
    retryVoice();
  };
  const restoredVoice = useRef(false);
  useEffect(()=>{
    if(restoredVoice.current)return;restoredVoice.current=true;
    for(const note of Object.values(voiceDrafts())){
      fetch(`/api/chats/${note.project}/files/${encodeURIComponent(note.name)}`).then(r=>{if(!r.ok)throw Error();return r.blob();}).then(blob=>sendVoice(blob,note.peaks,note.seconds,note,note)).catch(()=>toast('A saved voice note could not be reopened. The original file is still in your chat folder.'));
    }
  },[]);
  const command = async (text) => {
    const value=text.trim().toLowerCase();
    if(value==='/new' || /^(clear (this |the )?(conversation|chat|thread)|start a (fresh|new) (conversation|chat|thread))[.!]?$/.test(value)){await clearThread();return true;}
    if(['/stop','stop','stop working'].includes(value)){await api(`/api/chats/${pid}/stop`,{json:{}});return true;}
    if(value==='/model' || value.startsWith('/model ')){
      if(!model)return true;
      const want=value.slice(6).trim(), match=model.choices.find(m=>m===want)||model.choices.find(m=>m.includes(want));
      if(!want){toast(`Model — current: ${model.current || 'default'}`);setChoices(model.choices.map(m=>({label:m,text:'/model '+m})));}
      else if(want==='default' || match)await changeRuntime({model:want==='default'?'':match});
      else toast(`No model matching “${want}”.`);
      return true;
    }
    if(value.startsWith('/')){
      const result=await api('/api/command',{json:{text:text.trim()},timeout:120000});
      setChoices(result.choices?.length?result.choices.map(m=>({label:m,text:text.trim().split(' ')[0]+' '+m})):null);
      if(result.reply)toast(result.reply);
      if(value.startsWith('/model'))loadModel();
      if('awake' in result)setAwake(result.awake);
      return true;
    }
    return false;
  };
  // Clears one chat: the open one by default, or another from its ⋯ in the sidebar.
  const clearThread = async (target = pid) => {
    if (clearing) return;
    const busy = target === pid ? chat?.busy : chats.find((c) => c.id === target)?.busy;
    if (busy || outbox.some((m) => m.project === target && !['failed','voice-failed'].includes(m.delivery))) { toast('Stop or finish the reply before clearing this thread.'); return; }
    setClearing(true); generation.current++;
    try {
      const result = await api(`/api/chats/${target}/reset`, { json: {} , timeout: 60000 });
      sessionStorage.removeItem('ken-draft:' + target); if (target === pid) { setDraft(null); setChoices(null); }
      for(const note of Object.values(voiceDrafts()))if(note.project===target)saveVoiceDraft(note.id,null);
      setOutbox((all) => all.filter((m) => m.project !== target));
      if (pidRef.current === target) setChat({ pid: target, ...result });
      setStream((s) => ({ ...s, [target]: '' })); setActivity((a) => ({ ...a, [target]: '' }));
      toast('Thread cleared', { label: 'Undo', run: () => unclearThread(target) });
      refreshChats(); warm(target);
    } catch (e) { toast(e.message); }
    finally { setClearing(false); }
  };
  // Clear asks first (from the sidebar, the bar and the phone menu); typing /new is already a decision.
  const askClear = (id = pid) => setProjectDialog({ kind: 'clear', project: chats.find((c) => c.id === id) || { id, name: 'Ken' } });
  // Undo the latest Clear: the old messages come back on screen (nothing was deleted).
  const unclearThread = async (target) => {
    generation.current++;
    try {
      const result = await api(`/api/chats/${target}/unclear`, { json: {} });
      if (pidRef.current === target) setChat({ pid: target, ...result });
    } catch (e) { toast('Couldn’t undo that.'); }
  };
  const projects = today ? today.agents : [];
  const current = chats.find((c) => c.id === pid);
  // The page that is open when it is not a chat, and the tab it belongs to.
  const page = route.home ? 'home' : route.projects ? 'projects' : route.tasks ? 'tasks' : route.list ? 'agents' : null;
  const at = route.library ? 'library' : page === 'agents' ? 'brain' : page || (route.brain && pid === 'home' ? 'brain' : 'chat');
  useEffect(() => { clearTimeout(frontTimer.current); frontTimer.current = setTimeout(loadFront, Math.max(0, 3000 - (Date.now() - frontAt.current))); return () => clearTimeout(frontTimer.current); }, [tick, page, route.project]);
  useEffect(()=>{ if(!current||page)return; const next={...seen(),[pid]:Math.max(current.last_ts,Date.now()/1000)}; try{localStorage.setItem('ken-seen',JSON.stringify(next));}catch{} setSeenAt(next); },[pid,current?.last_ts,page]);
  // When you last read this chat, as of opening it: where the first unread reply starts.
  const opened = useRef({ pid: null, ts: 0 });
  if (opened.current.pid !== pid) opened.current = { pid, ts: seenAt[pid] || 0 };
  const visibleChat = chat && chat.pid === pid ? { ...chat, messages: [...chat.messages, ...outbox.filter((m) => m.project === pid && !chat.messages.some((saved) => saved.client_id === m.client_id))] } : null;
  // Claude Code or Codex being downloaded (the Mac app gets them when first needed), or a failed download.
  const getting = model && setup?.runtimes?.[model.backend], brainLabel = model?.backend === 'codex' ? 'ChatGPT' : 'Claude';
  const brainConnected = !setup || (model && (setup.providers?.[model.backend]?.connected ?? setup.connected));
  const waiting = Object.values(setup?.runtimes || {}).some((x) => x.progress !== undefined) || visibleChat?.busy;
  useEffect(() => { if (!waiting) return; const t = setInterval(loadSetup, 1500); return () => clearInterval(t); }, [waiting]);
  const accountConnected = (r) => {setSetup(r);loadModel();loadModelCatalog();warm(pid);};
  // Whether Ken can be reached, for the bar at the top of every page.
  const kenStatus = restarting ? '' : loadError || lost ? 'Can’t reach Ken' : offline || reconnecting ? (everOnline.current ? 'Reconnecting…' : 'Waking Ken up…') : getting ? (getting.error ? `Couldn’t download ${brainLabel}` : `Getting ${brainLabel} ready${getting.progress ? ` · ${Math.round(getting.progress * 100)}%` : '…'}`) : '';
  const kenRetry = restarting ? null : loadError ? load : lost ? () => location.reload() : getting?.error ? () => api('/api/setup', { json: { action: 'get-ready', backend: model.backend } }).then(setSetup).catch(() => {}) : null;
  const homeChat = chats.find((c) => c.id === 'home');
  const navCounts = { projects: front?.projects?.length || 0, tasks: front?.tasks?.open_count || 0 };
  const navDots = { chat: at !== 'chat' && !!homeChat && homeChat.last_ts > (seenAt.home || 0), brain: chats.some((c) => c.id !== 'home' && c.last_ts > (seenAt[c.id] || 0)) };
  const bare = !!page || (route.brain && pid === 'home');  // a page of Ken's own, not a chat: the plain bar on top
  return html`<div class=${'shell with-chats' + (sideHidden && !route.library ? ' side-hidden' : '')}><${Safe} where="nav"><${SideNav} at=${at} counts=${navCounts} dots=${navDots} libraryOn=${libraryOn} libData=${libData} libShow=${route.libShow} onSettings=${()=>openSettings()} onReport=${()=>setReporting(true)}/><//><main class="main">${route.library ? html`<${Safe} where="library"><${LibraryPage} toast=${toast} show=${route.libShow} onChanged=${setLibData}/><//>` : html`${updateFailed && html`<div class="update-failed" role="alert">Ken couldn’t update itself to ${updateFailed.version}. <a href=${updateFailed.url} target="_blank" rel="noopener">Download the new version</a> and drag it into Applications over this one. Your chats and memory stay.</div>`}${updateReady && !updateFailed && html`<div class="update-ready" role="status">${restarting ? `Restarting into Ken ${updateReady}…` : html`Ken ${updateReady} is ready.<button class="btn primary" onClick=${()=>window.kenDesktop.installUpdate()}>Restart now</button>`}</div>`}${appsNote && !appsLater && html`<div class="apps-bar" role="status">${appsNote.upgrade ? 'Ken has moved to a new system for connecting your apps. Update once to keep them working: it takes a minute.' : `Reconnect ${appsNote.reconnect.length > 2 ? appsNote.reconnect.slice(0, 2).join(', ') + ' and more' : appsNote.reconnect.join(' and ')} so Ken can use ${appsNote.reconnect.length > 1 ? 'them' : 'it'} again.`}<button class="btn primary" onClick=${() => openSettings('apps')}>${appsNote.upgrade ? 'Update apps' : 'Reconnect'}</button><button class="text-action" onClick=${() => { try { localStorage.setItem('apps-bar-later', new Date().toDateString()); } catch {} setAppsNote(null); }}>Later</button></div>`}${bare ? html`<${Safe} where="header"><${PageTop} sideHidden=${sideHidden} onSide=${toggleSide} status=${kenStatus} onRetry=${kenRetry} onSettings=${()=>openSettings()}/><//>` : html`<${Safe} where="header"><${ChatHeader} sideHidden=${sideHidden} onSide=${toggleSide} homeName=${chats.find((c) => c.id === 'home')?.name} phone=${phoneLinked} onPhone=${() => openSettings('phone')} jobs=${pid === 'home' && today ? today.running.filter((r) => r.project === 'home') : []} onJobs=${() => { const r = today.running.find((x) => x.project === 'home'); if (r) setRunId(r.id); }} title=${pid !== 'home' && current ? current : null} homeName=${chats.find((c) => c.id === 'home')?.name} brain=${route.brain} onSettings=${()=>openSettings()} onReport=${()=>setReporting(true)} onProjectMenu=${pid !== 'home' ? (picked)=>projectMenu(typeof picked === 'string' ? picked : null,pid) : null} pid=${pid} connected=${brainConnected} awake=${awake} onAwake=${()=>api('/api/command',{json:{text:awake?'/decaf':'/coffee'}}).then((r)=>{setAwake(r.awake);toast(r.awake?'☕ Coffee’s on — lock your screen anytime; Ken keeps working.':'Decaf — this computer can sleep as usual.');}).catch((e)=>toast(e.message))} status=${kenStatus} onRetry=${kenRetry} onClear=${() => askClear()} clearing=${clearing} model=${model?.pid === pid ? withWarning(model, meta.usage) : null} changingBrain=${changingBrain || visibleChat?.busy} catalog=${modelCatalog} onRuntime=${changeRuntime}/><//>`}
    ${(() => { const low = (meta.usage?.lines || []).filter((l) => l.low && !(ownAI && /credit/i.test(l.label))); if (!low.length) return '';
      const more = addMoreUrl(meta.usage, low[0].label), plans = HOSTED ? '/account/plans' : meta.usage.manage_url || meta.account_url;
      return html`<div class="update-ready plan-low" role="status"><span>${meta.usage.note || `Running low: ${low.map((l) => `${l.label.startsWith('Ken ') ? l.label : l.label.toLowerCase()}, ${l.left} left`).join('; ')}.`}</span>
        ${more && html`<a class="btn primary sm" href=${more}>Add $10</a>`}${plans && html`<a class="text-action" href=${plans}>${more ? 'See plans' : 'See options'}</a>`}</div>`; })()}
    <${Safe} where="main">${meta.off ? html`<${KenOff} toast=${toast}/>` : setup && setup.ask_ai ? html`<${FirstThink} usage=${meta.usage} onPick=${(backend) => api('/api/chats/home/runtime', { method: 'PUT', json: { backend } }).then(loadModel).catch(() => {})} onConnected=${(r) => { accountConnected(r); load(); }} onCredits=${(r) => { setSetup(r); loadModel(); load(); }}/>` : setup && !setup.connected ? html`<${FirstConnect} onPick=${(backend) => api('/api/chats/home/runtime', { method: 'PUT', json: { backend } }).then(loadModel).catch(() => {})} onDone=${accountConnected}/>` : page === 'home' ? html`<${Home} front=${front} onFront=${setFront} openRun=${setRunId}/>` : page === 'projects' ? (route.project ? html`<${ProjectPage} key=${route.project} id=${route.project} openRun=${setRunId}/>` : html`<${Projects} front=${front}/>`) : page === 'tasks' ? html`<${TasksPage} front=${front} onFront=${setFront} openRun=${setRunId}/>` : page === 'agents' ? html`<${ChatList} chats=${chats} seenAt=${seenAt} onAgentMenu=${(picked, id) => projectMenu(picked, id)} onNew=${()=>setNewProject(true)}/>` : setup && model && !brainConnected ? html`<div class="brain-connect"><p class="np-help">Choose Claude or ChatGPT at the top. You can connect both in Settings.</p><${Connect} key=${model.backend} backend=${model.backend} onDone=${accountConnected}/></div>` : route.brain ? html`<${About} key=${pid + ':' + (route.section || '')} page pid=${pid} start=${route.section} agents=${chats.filter((c) => c.id !== 'home')} libraryOn=${libraryOn} onPreview=${setPreview}/>` : html`<${ChatPage} emoji=${current?.emoji} seenTs=${opened.current.ts} voiceSetup=${setup?.voice} key=${pid + ':' + (chat && chat.pid === pid ? chat.cleared_at || 0 : 0)} pid=${pid} chat=${visibleChat} data=${today} files=${library.filter((f) => f.project === pid)} stream=${stream[pid]} activity=${activity[pid]} voice=${meta.voice && (!setup || setup.voice.state === 'ready')} toast=${toast} onPreview=${setPreview} draft=${pid === 'home' ? draft : null} onDraftUsed=${() => setDraft(null)} openRun=${setRunId} projects=${projects} onSend=${send} onVoice=${sendVoice} choices=${choices} onChoice=${(text)=>{setChoices(null);command(text).catch((e)=>toast(e.message));}} loadError=${loadError} onReload=${load} onAIAccounts=${()=>openSettings('claude')} onConnect=${(backend)=>openSettings('connect-' + backend)} usage=${meta.usage} libraryOn=${libraryOn} onTalk=${pid === 'home' && talk?.available ? () => setTalking(true) : null}/>`}<//>`}
    ${(!route.pid || route.library) && html`<${TabBar} at=${at} dots=${navDots}/>`}
  </main>
    ${docFile && html`<${Safe} where="DocViewer"><${DocViewer} file=${docFile} onClose=${() => setDocFile(null)}/><//>`}
    ${runId && html`<${Safe} where="RunDrawer"><${RunDrawer} rid=${runId} projects=${projects} tick=${tick} onClose=${() => setRunId(null)} toast=${toast}/><//>`}
    ${preview && html`<${Safe} where="PreviewModal"><${PreviewModal} file=${preview} onClose=${() => setPreview(null)} toast=${toast}/><//>`}
    ${bigFile && html`<${Safe} where="SendBigFile"><${SendBigFile} key=${bigFile} token=${bigFile} onClose=${() => setBigFile('')}/><//>`}
    ${talking && html`<${Safe} where="VoiceMode"><${VoiceMode} onClose=${() => { setTalking(false); checkTalk(); }}/><//>`}
    ${connections && html`<${Safe} where="Settings"><${Settings} tab=${connections} stick=${stick} onStick=${setStick} onStickSetup=${() => setStickOpen(true)} onTab=${(t) => history.replaceState(history.state, '', '#/settings/' + t) || setConnections(t)} meta=${meta} setup=${setup} onConnected=${accountConnected} toast=${toast} onClose=${closeSettings} onAddTool=${(name)=>{location.hash='#/';send(`Add ${name} as a tool for you. Set it up whichever way works best (an MCP server, a command-line tool or its API), and ask me for anything you need, one thing at a time. Keys go in Keys, not in this chat.`,[],undefined,'home').catch((e)=>toast(e.message));}}/><//>`}
    ${projectDialog?.kind==='keys' && html`<${Safe} where="About"><${About} pid=${projectDialog.project.id} onPreview=${setPreview} onClose=${()=>setProjectDialog(null)}/><//>`}
    ${projectDialog?.kind==='rename' && html`<${Safe} where="RenameProject"><${RenameProject} project=${projectDialog.project} onClose=${()=>setProjectDialog(null)} onDone=${()=>{setProjectDialog(null);refreshChats();}}/><//>`}
    ${projectDialog?.kind==='clear' && html`<${Safe} where="ClearChat"><${ClearChat} project=${projectDialog.project} clearing=${clearing} onClose=${()=>setProjectDialog(null)} onClear=${async()=>{const id=projectDialog.project.id;setProjectDialog(null);await clearThread(id);}}/><//>`}
    ${projectDialog?.kind==='remove' && html`<${Safe} where="RemoveProject"><${RemoveProject} project=${projectDialog.project} onClose=${()=>setProjectDialog(null)} onDone=${()=>{const gone=projectDialog.project.id;setProjectDialog(null);refreshChats();if(gone===pid)location.hash='#/';}}/><//>`}
    ${newProject && html`<${Safe} where="NewAgent"><${NewAgent} setup=${setup} onClose=${()=>setNewProject(false)} onCreated=${(p)=>{setNewProject(false);api('/api/chats', { list: true }).then(setChats).catch(()=>{});location.hash='#/p/'+p.id;}}/><//>`}
    ${stick && stickOpen && html`<${Safe} where="StickSetup"><${StickSetup} stick=${stick} onClose=${() => setStickOpen(false)}/><//>`}
    ${reporting && html`<${Safe} where="ReportProblem"><${ReportProblem} onClose=${() => setReporting(false)}/><//>`}
    ${toastMsg && html`<div class="toast" role="status">${toastMsg}${toastAction && html` · <button class="toast-action" onClick=${() => { setToastMsg(''); toastAction.run(); }}>${toastAction.label}</button>`}</div>`}
  </div>`;
}
// Hover cards for [data-tip]: one element on top of the page, shown after a short pause.
{
  const tip = document.createElement('div'); tip.className = 'tip'; tip.hidden = true; document.body.append(tip);
  let timer, target;
  addEventListener('mouseover', (e) => {
    const el = e.target.closest?.('[data-tip]');
    if (el === target) return;
    clearTimeout(timer); tip.hidden = true; target = el;
    if (!el) return;
    timer = setTimeout(() => {
      tip.textContent = el.dataset.tip; tip.hidden = false;
      const r = el.getBoundingClientRect(), w = tip.offsetWidth;
      tip.style.top = r.bottom + 8 + 'px'; tip.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.right - w)) + 'px';
    }, 300);
  });
  addEventListener('mousedown', () => { clearTimeout(timer); tip.hidden = true; });
}
render(html`<${App}/>`, document.getElementById('app'));
