'use strict';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const uid = (p) => p + Math.random().toString(36).slice(2, 10);
const clone = (o) => JSON.parse(JSON.stringify(o));
const pad2 = (n) => String(n).padStart(2, '0');
const naturalSort = (a, b) => a.localeCompare(b, 'vi', { numeric: true, sensitivity: 'base' });
// shooting order: photo time (EXIF), then the camera's file counter, then upload order
const byShot = (a, b) => ((a.taken_at || Infinity) - (b.taken_at || Infinity)) || naturalSort(a.filename || '', b.filename || '')
  || (a.created_at || 0) - (b.created_at || 0);

const MAX_SIDE = 2000;
const UPLOAD_CONCURRENCY = 6;
const ORIGINAL_CONCURRENCY = 2;

const S = { catalog: [], cert: null, images: [], pending: [], step: 1, catEdit: null, catKey: null, store: 'none', heic: true, showAll: {}, imgCursor: 0, rejects: {}, thumbFilter: {} };

// ---------------- helpers ----------------

async function api(path, opts = {}) {
  const o = { ...opts, headers: { ...(opts.headers || {}) } };
  if (o.json !== undefined) {
    o.body = JSON.stringify(o.json);
    o.headers['Content-Type'] = 'application/json';
    delete o.json;
  }
  const r = await fetch(path, o);
  if (r.status === 401 && path !== '/api/login') {
    showLogin();
    throw new Error('Phiên đăng nhập đã hết hạn');
  }
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch (_) { /* not json */ }
    throw Object.assign(new Error(msg || `HTTP ${r.status}`), { status: r.status });
  }
  return (r.headers.get('content-type') || '').includes('json') ? r.json() : r;
}

let toastTimer, toastLast = { msg: '', n: 0, at: 0 };
// undo toasts stay ≥12s and pause while hovered/focused (WCAG 2.2.1)
function toast(msg, bad = false, action = null) {
  const el = $('#toast');
  const now = Date.now();
  const repeat = !action && msg === toastLast.msg && now - toastLast.at < 6000;
  toastLast = { msg, n: repeat ? toastLast.n + 1 : 1, at: now };
  el.innerHTML = `<span class="toast-msg">${esc(msg)}${toastLast.n > 1 ? ` <b>(×${toastLast.n})</b>` : ''}</span>`;
  if (action) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'small toast-action';
    b.textContent = action.label;
    b.addEventListener('click', () => { el.hidden = true; action.run(); });
    el.append(b);
  }
  const x = document.createElement('button');
  x.type = 'button';
  x.className = 'toast-x';
  x.setAttribute('aria-label', 'Đóng thông báo');
  x.textContent = '✕';
  x.addEventListener('click', () => { el.hidden = true; });
  el.append(x);
  el.className = 'toast' + (bad ? ' bad' : '');
  el.hidden = false;
  announce(action ? `${msg}. Bấm ${action.label} để hoàn tác.` : msg);
  const ms = action ? 12000 : bad ? 7000 : 3500;
  const arm = () => { clearTimeout(toastTimer); toastTimer = setTimeout(() => { el.hidden = true; }, ms); };
  el.onmouseenter = el.onfocusin = () => clearTimeout(toastTimer);
  el.onmouseleave = el.onfocusout = (e) => { if (!el.contains(e.relatedTarget)) arm(); };
  arm();
}

function announce(msg) {
  const el = $('#live');
  if (el) { el.textContent = ''; setTimeout(() => { el.textContent = msg; }, 50); }
}

let lastFocus = null;
function dialog(html, cls = '') {
  const body = $('#dialog-body');
  const dlg = $('#dialog');
  if (!dlg.open) lastFocus = { el: document.activeElement, id: document.activeElement?.dataset?.focus };
  body.innerHTML = html;
  dlg.className = cls;
  const h = $('h2', body);
  if (h) { h.id = 'dialog-title'; dlg.setAttribute('aria-labelledby', 'dialog-title'); }
  if (!dlg.open) dlg.showModal();
  $$('[data-close]', body).forEach((b) => b.addEventListener('click', closeDialog));
  ($('[autofocus]', body) || $('input, select, textarea, button:not([data-close])', body))?.focus();
  return body;
}
function closeDialog() { $('#dialog').close(); }
$('#dialog').addEventListener('close', () => setTimeout(() => {
  if (!lastFocus || $('#dialog').open) return;
  const target = lastFocus.el?.isConnected ? lastFocus.el : lastFocus.id && $(`[data-focus="${CSS.escape(lastFocus.id)}"]`);
  target?.focus?.();
  lastFocus = null;
}, 30));

// styled replacement for confirm(): resolves true/false
function ask(title, html = '', { ok = 'Đồng ý', cancel = 'Huỷ', danger = false } = {}) {
  return new Promise((resolve) => {
    let answered = false;
    const body = dialog(`
      <h2>${esc(title)}</h2>
      ${html ? `<div class="ask-body">${html}</div>` : ''}
      <div class="row dlg-actions"><button type="button" class="ghost" data-ans="0">${esc(cancel)}</button>
        <button type="button" class="${danger ? 'danger solid' : ''}" data-ans="1">${esc(ok)}</button></div>`, 'narrow');
    $('[data-ans="1"]', body).focus();
    $$('[data-ans]', body).forEach((b) => b.addEventListener('click', () => { answered = true; closeDialog(); resolve(b.dataset.ans === '1'); }));
    $('#dialog').addEventListener('close', () => { if (!answered) resolve(false); }, { once: true });
  });
}

const snapshotCert = () => clone({ groups: S.cert.data.groups, chips: S.cert.data.chips, placed: S.cert.data.placed, placedAt: S.cert.data.placedAt || {}, userSkip: S.cert.data.userSkip || {} });
function undoable(msg, snap, after = () => renderReview()) {
  const certId = S.cert.id;
  toast(msg, false, {
    label: 'Hoàn tác',
    run: () => {
      if (S.cert?.id !== certId) return;
      Object.assign(S.cert.data, clone(snap));
      save();
      after();
      announce('Đã hoàn tác');
    },
  });
}

// Ctrl/Cmd+Z history of the certificate data: every save() records the state before it; edits less than a second apart
// (typing, dragging) are one step. Uploaded/deleted photos live on the server and are not part of it.
const HIST_MAX = 60;
const hist = { cert: null, base: null, undo: [], redo: [], at: 0 };
function histTrack() {
  if (!S.cert) return;
  if (hist.cert !== S.cert.id) Object.assign(hist, { cert: S.cert.id, base: clone(S.cert.data), undo: [], redo: [], at: 0 });
}
function histRecord() {
  if (!S.cert) return;
  if (hist.cert !== S.cert.id) return histTrack();
  const now = Date.now();
  if (now - hist.at > 1000) {
    hist.undo.push(hist.base);
    if (hist.undo.length > HIST_MAX) hist.undo.shift();
    hist.redo = [];
  }
  hist.at = now;
  hist.base = clone(S.cert.data);
}
function histStep(back) {
  if (!S.cert || hist.cert !== S.cert.id) return;
  const from = back ? hist.undo : hist.redo;
  if (!from.length) return announce(back ? 'Không còn thao tác để hoàn tác' : 'Không còn thao tác để làm lại');
  (back ? hist.redo : hist.undo).push(clone(S.cert.data));
  const state = from.pop();
  const cfg = Object.fromEntries(CFG_KEYS.filter((k) => k in S.cert.data).map((k) => [k, S.cert.data[k]]));
  for (const k of Object.keys(S.cert.data)) delete S.cert.data[k];
  Object.assign(S.cert.data, clone(state), cfg);
  hist.base = clone(state);
  hist.at = 0;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveNow, 300);
  const y = window.scrollY;
  [renderInfo, renderGroups, renderReview, renderPreview][S.step - 1]?.();
  renderSide();
  window.scrollTo(0, y);
  toast(back ? 'Đã hoàn tác (Ctrl+Shift+Z để làm lại)' : 'Đã làm lại');
}
document.addEventListener('keydown', (e) => {
  if (!(e.ctrlKey || e.metaKey) || e.altKey || !S.cert || $('#dialog').open) return;
  if (e.target.closest('input, textarea, select, [contenteditable]')) return;
  const k = e.key.toLowerCase();
  if (k === 'z' || k === 'y') {
    e.preventDefault();
    if (S.view === 'cfg') return k === 'z' && !e.shiftKey ? cfgUndo() : null;
    histStep(k === 'z' && !e.shiftKey);
  }
});

// press on a "has a label" box and drag across others: every box passed over gets the state the first one switched to
const TEM_BOX = 'input[type=checkbox][data-tem], input[type=checkbox][data-a="co_tem"], input[type=checkbox][data-f="co_tem"], input[type=checkbox][name="co_tem"]';
const tick = { on: false, want: false, scope: null, done: new Set(), moved: false, start: null, synthetic: false };
const temBoxAt = (x, y) => {
  const el = document.elementFromPoint(x, y);
  return el?.matches?.(TEM_BOX) ? el : el?.closest?.('label')?.querySelector(TEM_BOX) || null;
};
const boxId = (box) => [box.closest('[data-og]')?.dataset.og, box.closest('[data-acc]')?.dataset.acc, box.dataset.tem, box.name].join('|');
function tickBox(box) {
  const id = boxId(box);
  if (tick.done.has(id)) return;
  tick.done.add(id);
  if (box.checked === tick.want || box.disabled) return;
  tick.synthetic = true;
  box.click();
  tick.synthetic = false;
}
document.addEventListener('pointerdown', (e) => {
  if (e.button !== 0) return;
  const box = temBoxAt(e.clientX, e.clientY);
  if (!box) return;
  Object.assign(tick, { on: true, want: !box.checked, scope: box.closest('table, ul, ol, .tem-list, .card, section, form') || document.body,
    done: new Set([boxId(box)]), moved: false, start: box });
});
document.addEventListener('pointermove', (e) => {
  if (!tick.on) return;
  const box = temBoxAt(e.clientX, e.clientY);
  if (tick.scope && !tick.scope.isConnected) tick.scope = document.body;
  if (!box || !tick.scope.contains(box) || tick.done.has(boxId(box))) return;
  if (!tick.moved) {
    tick.moved = true;
    document.body.classList.add('tick-drag');
    if (tick.start?.isConnected && tick.start.checked !== tick.want) { tick.synthetic = true; tick.start.click(); tick.synthetic = false; }
  }
  tickBox(box);
});
const endTick = () => {
  if (!tick.on) return;
  tick.on = false;
  document.body.classList.remove('tick-drag');
  if (tick.moved) {
    announce(`Đã ${tick.want ? 'bật' : 'tắt'} có tem cho ${tick.done.size} mục`);
    // the click the browser fires on release would flip the box under the pointer back
    const swallow = (ev) => { if (!tick.synthetic && ev.target.closest?.('label, input')) { ev.preventDefault(); ev.stopPropagation(); } };
    document.addEventListener('click', swallow, { capture: true, once: true });
    setTimeout(() => document.removeEventListener('click', swallow, { capture: true }), 0);
  }
};
document.addEventListener('pointerup', endTick);
document.addEventListener('pointercancel', endTick);

let saveTimer;
function save() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveNow, 500);
  histRecord();
  if (S.cert) renderSide();
}
async function saveNow({ strict = false } = {}) {
  clearTimeout(saveTimer);
  if (!S.cert) return;
  try {
    await api(`/api/certs/${S.cert.id}`, { method: 'PUT', json: S.cert.data });
  } catch (e) {
    if (strict) throw e;
    toast('Lưu thất bại: ' + e.message, true);
  }
}

