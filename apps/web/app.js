'use strict';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const uid = (p) => p + Math.random().toString(36).slice(2, 10);
const clone = (o) => JSON.parse(JSON.stringify(o));
const pad2 = (n) => String(n).padStart(2, '0');
const naturalSort = (a, b) => a.localeCompare(b, 'vi', { numeric: true, sensitivity: 'base' });
// Names come from the local line-art sprite in index.html, never from document text.
const icon = name => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><use href="#ui-${name}"/></svg>`;
// Use the same capture order for thumbnails, serial placement and the Astra photo numbers.
let shotRank = new Map();
const byShot = (a, b) => ((shotRank.get(a.id) ?? Infinity) - (shotRank.get(b.id) ?? Infinity))
  || ((a.taken_at || Infinity) - (b.taken_at || Infinity)) || naturalSort(a.filename || '', b.filename || '')
  || (a.created_at || 0) - (b.created_at || 0);

function setShotOrder(ids) {
  shotRank = new Map(ids.map((id, i) => [id, i]));
  S.images.sort(byShot);
}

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
  x.innerHTML = icon('close');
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
  S.reviewEpoch = (S.reviewEpoch || 0) + 1;
  if (S.astraReview) showAstraFindings(null);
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

// ---------------- auth + boot ----------------

function showLogin() {
  window.stopAstra?.();
  clearTimeout(pollTimer);
  pollTimer = null;
  if ($('#login-form')) return;
  $('#nav').hidden = true;
  $('#app').innerHTML = `
    <div class="card login">
      <h1 class="brand"><img class="brand-mark" src="/static/aticert.svg?v=66" alt="">Đăng nhập ATICert</h1>
      <form id="login-form" class="row" style="flex-direction:column;align-items:stretch">
        <label class="field"><span>Mật khẩu</span><input type="password" id="pw" autocomplete="current-password" autofocus></label>
        <button type="submit">Đăng nhập</button>
      </form>
    </div>`;
  $('#login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      await api('/api/login', { method: 'POST', json: { password: $('#pw').value } });
      boot();
    } catch (err) {
      toast(err.message, true);
    }
  });
}

async function boot() {
  const me = await api('/api/me');
  if (!me.logged_in) return showLogin();
  $('#nav').hidden = false;
  $('#logout').hidden = !me.auth;
  S.catalog = await api('/api/catalog');
  window.startAstra?.();
  route();
  if (!healthStarted) { healthStarted = true; pollHealth(); }
}

let healthStarted = false;
const UI_VERSION = new URL(document.currentScript?.src || location.href).searchParams.get('v') || '';

async function pollHealth() {
  try {
    const h = await api('/api/health');
    if (h.store) S.store = h.store;
    if (typeof h.heic === 'boolean') S.heic = h.heic;
    if (h.ui && UI_VERSION && h.ui !== UI_VERSION) {
      const busy = S.pending.length || UP.queue.length || UP.active || UP.origQueue.length || UP.origActive || S.importing || S.cert?.appending;
      if (!busy) {
        await saveNow();
        location.reload();
        return;
      }
    }
    const el = $('#ai-status');
    const text = h.vision ? `AI sẵn sàng${h.queue ? ` · chờ đọc ${h.queue}` : ''}` : 'AI đang khởi động';
    if (el.textContent !== text && !h.vision !== el.classList.contains('warn')) announce(text);
    el.className = 'ai-status ' + (h.vision ? 'ok' : 'warn');
    el.textContent = text;
    el.title = h.vision_concurrency ? `Gửi tối đa ${h.vision_concurrency} yêu cầu đọc ảnh cùng lúc` : '';
  } catch (_) { /* ignore */ }
  setTimeout(pollHealth, 15000);
}

$('#logout').addEventListener('click', async () => {
  await api('/api/logout', { method: 'POST' });
  S.cert = null;
  showLogin();
});

window.addEventListener('hashchange', route);
$('#skip-link').addEventListener('click', (e) => {
  e.preventDefault();
  const target = $('#step') ? ($('#step h2, #step h3')?.closest('section, details') || $('#app')) : $('#app');
  $('#app').focus();
  target.scrollIntoView();
});
window.addEventListener('beforeunload', (e) => {
  if (UP.queue.length || UP.active || UP.origQueue.length || UP.origActive || S.importing || S.cert?.appending) {
    e.preventDefault();
    e.returnValue = '';
  }
});

async function route() {
  // Keep the live progress controls when the step containing them is replaced.
  if (uploadBar.parentElement !== document.body) document.body.append(uploadBar);
  const parts = location.hash.replace(/^#\/?/, '').split('/');
  if (parts[0] !== 'cert' || parts[1] !== pendingConfig?.cert.id || parts[2] !== 'cfg') pendingConfig = null;
  try {
    if (parts[0] === 'cert' && parts[1]) {
      const view = ['cfg', 'append'].includes(parts[2]) ? parts[2] : '';
      return await openCert(parts[1], view ? 1 : Number(parts[2] || 1), view);
    }
    if (parts[0] === 'catalog') {
      await saveNow();
      S.cert = null;
      renderSide();
      return renderCatalog(parts[1] ? decodeURIComponent(parts[1]) : null);
    }
    if (parts[0] === 'train') {
      await saveNow();
      S.cert = null;
      renderSide();
      return renderTrain();
    }
    await renderList();
    return renderSide();
  } catch (e) {
    toast(e.message, true);
  }
}

// ---------------- certificate list ----------------

function connectReviewer() {
  const body = dialog(`<h2>Kết nối AI cá nhân</h2>
    <p>Chọn công cụ đã đăng nhập trên máy bạn. Tài khoản này sẽ dùng hạn mức của bạn để kiểm tra tem.</p>
    <label class="field"><span>Công cụ</span><select data-provider autofocus>
      <option value="codex">Codex</option><option value="claude">Claude Code</option>
    </select></label>
    <label class="field"><span>Chạy lệnh này trong Terminal hoặc PowerShell</span>
      <textarea rows="3" readonly spellcheck="false" data-command></textarea></label>
    <p class="small muted">Cần Node.js 18+, Git và Python 3.9+. Khi trang xác nhận mở ra, chỉ kết nối nếu mã trùng với Terminal.</p>
    <div class="row dlg-actions"><button type="button" class="ghost" data-close>Đóng</button>
      <button type="button" data-copy>Sao chép lệnh</button></div>`, 'narrow');
  const provider = $('[data-provider]', body), command = $('[data-command]', body);
  const update = () => {
    const name = provider.value === 'claude' ? 'claude' : 'codex';
    command.value = `npx -y github:HoangAnh1311/ati-cert ${name} --url ${location.origin}`;
  };
  provider.onchange = update;
  update();
  $('[data-copy]', body).onclick = async () => {
    try {
      await navigator.clipboard.writeText(command.value);
      toast('Đã sao chép lệnh');
    } catch {
      command.focus();
      command.select();
      toast('Nhấn Ctrl+C hoặc ⌘C để sao chép');
    }
  };
}

async function renderList() {
  await saveNow();
  S.cert = null;
  const certs = await api('/api/certs');
  const drafts = certs.filter((c) => c.status === 'draft');
  $('#app').innerHTML = `
    <div class="page-head">
      <h1>Chứng thư</h1>
      <div class="row">
        ${/^https:\/\/[a-z0-9.-]+(?::\d+)?$/.test(location.origin) ? '<button class="link-btn" id="connect-reviewer">Kết nối AI cá nhân</button>' : ''}
        <button class="ghost" id="append-cert" ${drafts.length ? '' : 'disabled title="Chưa có bản nháp"'}>Bổ sung vào bản nháp</button>
        <button id="new-cert">${icon('plus')} Tạo chứng thư mới</button>
      </div>
    </div>
    <div class="card flush" id="cert-card">
      ${certs.length ? pickBar({ cls: 'm-only' }) : ''}
      <table class="list cert-list">
        <thead><tr><th scope="col" class="pick-col">${pickAll('Chọn tất cả chứng thư')}</th><th scope="col">Chứng thư</th><th scope="col">Đơn vị yêu cầu</th><th scope="col">Tiến độ</th><th scope="col">Trạng thái</th><th scope="col"><span class="sr-only">Thao tác</span></th></tr></thead>
        <tbody>
          ${certs.map((c) => `
            <tr data-cert="${c.id}">
              <td class="pick-col">${pickBox('certs', c.id, `Chọn chứng thư ${c.so ? `số ${c.so}` : c.don_vi || 'chưa có số'}`)}</td>
              <td data-label="Chứng thư"><a href="#/cert/${c.id}/1" class="cert-name">${c.so ? `Số ${esc(c.so)}` : '<span class="muted">Chưa có số</span>'}</a>
                <div class="sub" data-sub>${esc([c.ngay, `sửa lúc ${fmtWhen(c.updated_at)}`].filter(Boolean).join(' · '))}</div></td>
              <td data-label="Đơn vị">${esc(c.don_vi) || '<span class="muted">–</span>'}</td>
              <td data-label="Tiến độ" data-progress><span class="muted">…</span></td>
              <td data-label="Trạng thái">${c.status === 'exported'
                ? `<span class="badge success">${icon('check')} Đã xuất ${new Date(c.exported_at * 1000).toLocaleDateString('vi-VN')}</span>`
                : '<span class="badge neutral">Nháp</span>'}</td>
              <td class="menu-cell"><div class="menu">
                <button type="button" class="icon-btn" data-menu aria-haspopup="true" aria-expanded="false" aria-label="Thao tác khác">${icon('more')}</button>
                <div class="menu-pop" role="menu" hidden>
                  ${c.status === 'draft' ? `<button type="button" role="menuitem" data-append="${c.id}">Bổ sung yêu cầu giám định</button>` : ''}
                  <button type="button" role="menuitem" class="danger-text" data-del="${c.id}">Xoá chứng thư…</button></div>
              </div></td>
            </tr>`).join('') || '<tr><td colspan="6" class="muted">Chưa có chứng thư nào. Bấm “Tạo chứng thư mới” để bắt đầu.</td></tr>'}
        </tbody>
      </table>
    </div>`;
  $('#connect-reviewer')?.addEventListener('click', connectReviewer);
  $('#new-cert').addEventListener('click', async () => {
    const c = await api('/api/certs', { method: 'POST' });
    location.hash = `#/cert/${c.id}/1`;
  });
  const append = (id) => { location.hash = `#/cert/${id}/append`; };
  $$('[data-append]').forEach((b) => b.addEventListener('click', () => append(b.dataset.append)));
  $('#append-cert').addEventListener('click', () => {
    const body = dialog(`<h2>Bổ sung yêu cầu giám định</h2>
      <label class="field"><span>Chọn bản nháp</span>
        <select id="append-target" autofocus>
          <option value="">Chọn chứng thư đang làm…</option>
          ${drafts.map((c) => `<option value="${c.id}">${esc([c.so || `Chưa có số (${c.id.slice(-6)})`, c.don_vi, fmtWhen(c.updated_at)].filter(Boolean).join(' · '))}</option>`).join('')}
        </select>
      </label>
      <div class="row dlg-actions"><button type="button" class="ghost" data-close>Huỷ</button>
        <button type="button" id="append-open" disabled>Tiếp tục</button></div>`, 'narrow');
    const select = $('#append-target', body), next = $('#append-open', body);
    select.onchange = () => { next.disabled = !select.value; };
    next.onclick = () => { closeDialog(); append(select.value); };
  });
  bindMenus($('#app'));
  pickCertList(certs);
  $$('[data-del]').forEach((b) => b.addEventListener('click', async () => {
    const tr = b.closest('tr');
    const name = $('.cert-name', tr).textContent.trim();
    if (!await ask(`Xoá chứng thư “${name}”?`, '<p>Toàn bộ ảnh đã tải lên của chứng thư này cũng bị xoá. <b>Không hoàn tác được.</b></p>', { ok: 'Xoá chứng thư', danger: true })) return;
    await api(`/api/certs/${b.dataset.del}`, { method: 'DELETE' });
    renderList();
  }));
  mapLimit(certs, 4, async (c) => {
    const full = await api(`/api/certs/${c.id}`).catch(() => null);
    const tr = $(`[data-cert="${c.id}"]`);
    if (!full || !tr || S.cert) return;
    const file = full.data.groups?.find((g) => g.source?.file)?.source.file;
    if (!c.so && file) $('.cert-name', tr).innerHTML = `<span class="file-name">${icon('file')} ${esc(file)}</span>`;
    const p = certProgress(full, c.images);
    $('[data-progress]', tr).innerHTML = `<span class="step-tag">Bước ${p.step}/4</span> ${p.text ? `<span class="${p.cls}">${esc(p.text)}</span>` : ''}`;
    $('a', tr).href = `#/cert/${c.id}/${p.step}`;
  });
}

function certProgress(cert, nImages) {
  const groups = (cert.data.groups || []).filter((g) => g.item);
  if (cert.status === 'exported') return { step: 4, text: 'Đã xuất', cls: 'success-text' };
  if (!groups.length) return { step: 1, text: 'Chưa có thiết bị', cls: 'muted' };
  if (!nImages) return { step: 2, text: 'Chưa có ảnh', cls: 'muted' };
  const chips = cert.data.chips || {};
  let open = 0;
  for (const g of groups) for (const r of labeledRows(g)) if (!labelState(g, r, chips).done) open++;
  return open ? { step: 3, text: `${open} dòng cần xử lý`, cls: 'warning-text' } : { step: 4, text: 'Sẵn sàng xuất', cls: 'success-text' };
}

function bindMenus(root) {
  $$('[data-menu]', root).forEach((b) => b.addEventListener('click', (e) => {
    e.stopPropagation();
    const pop = b.nextElementSibling;
    const open = pop.hidden;
    $$('.menu-pop').forEach((p) => { p.hidden = true; p.previousElementSibling?.setAttribute('aria-expanded', 'false'); });
    pop.hidden = !open;
    b.setAttribute('aria-expanded', String(open));
    if (open) $('button', pop)?.focus();
  }));
}
document.addEventListener('click', (e) => { if (!e.target.closest('.menu')) $$('.menu-pop').forEach((p) => { p.hidden = true; }); });
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  const pop = $$('.menu-pop').find((p) => !p.hidden);
  if (pop) { pop.hidden = true; pop.previousElementSibling?.focus(); }
});

// ---------------- certificate editor ----------------

async function openCert(id, step, view = '') {
  await cfgSaveNow();
  if (!S.cert || S.cert.id !== id) {
    await saveNow();
    S.cert = await api(`/api/certs/${id}`);
    S.images = [];
    S.imgCursor = 0;
    await fetchImages();
    const d = S.cert.data;
    d.groups ||= [];
    d.chips ||= {};
    d.placed ||= {};
    for (const g of d.groups) {
      // rows the old client switched on by itself and nobody confirmed: turn them back into a question (temSuggestions)
      for (const a of g.item?.phu_kien || []) {
        if (a.autoTem && !((g.cells || {})[a.key] || []).flat().some((cid) => d.chips[cid])) { a.co_tem = false; delete a.autoTem; }
      }
      ensureCells(g);
    }
    histTrack();
  } else {
    await saveNow();
  }
  S.step = step;
  S.view = view;
  $('#app').innerHTML = `
    <div class="page-head">
      <div>
        <div class="eyebrow">Bước ${step}/4 · ${STEPS[step - 1]}${view === 'cfg' ? ' · Bản nháp từ file cấu hình' : ''}</div>
        <h1>${esc(certTitle())} <span id="cert-status">${statusBadge()}</span></h1>
      </div>
    </div>
    <div id="step"></div>`;
  (view === 'cfg' ? renderCfg : [renderInfo, renderGroups, renderReview, renderPreview][step - 1])?.();
  renderSide();
  startPolling();
}

const STEPS = ['Thông tin chung', 'Thiết bị & ảnh', 'Duyệt chứng thư', 'Xem trước & xuất'];

// one line per step: state (done / todo / warn / busy / danger / idle) + short reason, so the user never has to remember where things stand
function stepStates() {
  const d = S.cert.data;
  const groups = d.groups.filter((g) => g.item);
  const imgs = S.images;
  const busy = imgs.filter((i) => i.status === 'pending' || i.status === 'analyzing').length;
  const failed = imgs.filter((i) => i.status === 'error').length;
  let open = 0;
  for (const g of groups) for (const r of labeledRows(g)) if (!labelState(g, r, d.chips).done) open++;
  const findings = S.astraReview?.cert === S.cert ? $$('#step [data-astra-note]').length : 0;
  const sorted = groups.length && imgs.length && !open && !findings;
  return [
    groups.length ? ['done', `${groups.length} thiết bị`] : ['todo', 'Chưa có thiết bị'],
    !imgs.length ? ['todo', 'Chưa có ảnh'] : busy ? ['busy', `AI đang đọc ${busy} ảnh`] : failed ? ['danger', `${failed} ảnh lỗi`]
      : trayImgs().length ? ['warn', `${trayImgs().length} ảnh chưa xếp thiết bị`] : ['done', `${imgs.length} ảnh`],
    !imgs.length ? ['idle', 'Chờ ảnh'] : findings ? ['warn', `${S.astraReview.name} · ${findings} ảnh cần xem`] : open ? ['warn', `${open} dòng cần xử lý`] : ['done', 'Đã xếp xong'],
    S.cert.status === 'exported' ? ['done', 'Đã xuất'] : sorted ? ['todo', 'Sẵn sàng xuất'] : ['idle', 'Chưa sẵn sàng'],
  ];
}

const STATE_ICON = { done: icon('check'), warn: icon('alert'), danger: icon('close'), busy: icon('clock') };
const STATE_WORD = { done: 'xong', warn: 'cần xử lý', danger: 'có lỗi', busy: 'đang chạy', todo: 'chưa làm', idle: 'chưa tới' };
let sideFrame = 0;
function renderSide() {
  cancelAnimationFrame(sideFrame);
  sideFrame = requestAnimationFrame(() => {
    const box = $('#side-cert');
    const route = location.hash.replace(/^#\/?/, '').split('/')[0] || 'list';
    $$('#nav [data-nav]').forEach((a) => {
      const on = a.dataset.nav === (route === 'cert' ? 'list' : route);
      a.classList.toggle('active', on);
      on ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current');
    });
    $('#mobile-ctx').textContent = S.cert ? `Bước ${S.step}/4 · ${STEPS[S.step - 1]}` : route === 'catalog' ? 'Danh mục sản phẩm' : route === 'train' ? 'Dữ liệu train' : 'Chứng thư';
    if (!S.cert) { box.hidden = true; box.innerHTML = ''; return; }
    const id = S.cert.id;
    const states = stepStates();
    box.hidden = false;
    box.innerHTML = `
      <div class="side-cert-head">
        <span class="side-ico" aria-hidden="true">${icon('edit')}</span>
        <div class="side-label"><div class="side-cert-title" title="${esc(certTitle())}">${esc(certTitle().replace(/^Chứng thư\s*·\s*/, ''))}</div>${statusBadge()}</div>
      </div>
      <ol class="side-steps" aria-label="Các bước của chứng thư">
        ${STEPS.map((s, i) => {
          const [state, text] = states[i];
          const cur = i + 1 === S.step;
          return `<li><a href="#/cert/${id}/${i + 1}" class="side-step st-${state}${cur ? ' active' : ''}" ${cur ? 'aria-current="step"' : ''} title="${i + 1}. ${s} – ${esc(text)}">
            <span class="step-dot" aria-hidden="true">${STATE_ICON[state] || i + 1}</span>
            <span class="side-label"><span class="step-name">${i + 1}. ${s}</span><span class="step-meta">${esc(text)}</span></span>
            <span class="sr-only">(${STATE_WORD[state]})</span></a></li>`;
        }).join('')}
      </ol>`;
  });
}

const SIDE_KEY = 'gskt.side.collapsed';
const narrow = () => matchMedia('(max-width: 900px)').matches;
function setCollapsed(on) {
  $('#shell').classList.toggle('side-collapsed', on);
  const b = $('#side-collapse');
  b.setAttribute('aria-expanded', String(!on));
  b.setAttribute('aria-label', on ? 'Mở rộng thanh bên' : 'Thu gọn thanh bên');
  b.innerHTML = icon(on ? 'expand' : 'collapse');
  localStorage.setItem(SIDE_KEY, on ? '1' : '');
}
function setDrawer(open) {
  $('#shell').classList.toggle('side-open', open);
  $('#side-backdrop').hidden = !open;
  $('#side-open').setAttribute('aria-expanded', String(open));
  if (open) $('#sidebar a, #sidebar button')?.focus();
}
setCollapsed(!!localStorage.getItem(SIDE_KEY));
$('#side-collapse').addEventListener('click', () => (narrow() ? setDrawer(false) : setCollapsed(!$('#shell').classList.contains('side-collapsed'))));
$('#side-open').addEventListener('click', () => setDrawer(true));
$('#side-backdrop').addEventListener('click', () => { setDrawer(false); $('#side-open').focus(); });
$('#sidebar').addEventListener('click', (e) => { if (narrow() && e.target.closest('a')) setDrawer(false); });
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && $('#shell').classList.contains('side-open')) { setDrawer(false); $('#side-open').focus(); }
  if (e.key === '[' && !e.ctrlKey && !e.metaKey && !e.altKey && !e.target.closest('input, textarea, select, [contenteditable]') && !narrow()) {
    setCollapsed(!$('#shell').classList.contains('side-collapsed'));
  }
});

function certTitle() {
  const d = S.cert.data;
  const file = d.groups.find((g) => g.source?.file)?.source.file;
  return d.info.so ? `Chứng thư số ${d.info.so}` : file ? `Chứng thư · ${file.replace(/\.docx?$/i, '')}` : 'Chứng thư mới (chưa có số)';
}
const statusBadge = () => (S.cert.status === 'exported' ? `<span class="badge success">${icon('check')} Đã xuất</span>` : '<span class="badge neutral">Nháp</span>');

async function fetchImages() {
  const certId = S.cert.id;
  const res = await api(`/api/certs/${certId}/images?since=${S.imgCursor}`);
  if (S.cert?.id !== certId) return false;
  const sig = (i) => `${i.status}|${i.attempt}|${i.has_original}|${i.has_main}|${i.error || ''}|${i.ai ? 1 : 0}|${poolSig(i)}`;
  let changed = false;
  if (res.full) {
    const before = S.images.map((i) => i.id + sig(i)).join();
    const known = new Map(S.images.map((i) => [i.id, i]));
    for (const i of res.images) if (known.has(i.id) && known.get(i.id).group_id !== i.group_id) forgetImage(i.id, true);
    S.images = res.images.map((i) => keepText(known.get(i.id), i));
    changed = before !== S.images.map((i) => i.id + sig(i)).join();
  } else {
    if (res.deleted.length) {
      const gone = new Set(res.deleted);
      const n = S.images.length;
      S.images = S.images.filter((i) => !gone.has(i.id));
      changed ||= n !== S.images.length;
    }
    for (const row of res.images) {
      const at = S.images.findIndex((i) => i.id === row.id);
      if (at < 0) { S.images.push(row); changed = true; continue; }
      if (sig(S.images[at]) !== sig(row)) changed = true;
      if (S.images[at].group_id !== row.group_id) forgetImage(row.id, true);
      S.images[at] = keepText(S.images[at], row);
    }
  }
  S.imgCursor = res.now;
  if (res.shot_order) setShotOrder(res.shot_order);
  if (res.seq) {
    const next = JSON.stringify(res.seq);
    if (next !== S.seqSig) { S.seq = res.seq; S.seqSig = next; changed = true; }
  }
  return changed;
}

// Row from the shooting-order pass (server app/sequence.py); falls back to the AI's own pick.
const seqOf = (img) => S.seq?.[img.group_id]?.kinds?.[img.id];
const proofOf = (img) => S.seq?.[img.group_id]?.proof?.[img.id];
function kindOf(img) {
  const rows = proofOf(img)?.rows;
  if (rows?.length === 1) return rows[0];
  const seq = seqOf(img);
  return seq && seq.kind ? seq.kind : img.ai?.kind;
}
// Serials fused across the repeated shots of one label (server app/fuse.py): {sn: [...]} or {attach} for an SN-less shot.
const fuseOf = (img) => S.seq?.[img.group_id]?.fuse?.[img.id];
const fuseSig = (img) => [...(fuseOf(img)?.sn || []), ...(fuseOf(img)?.flag || []).map((f) => (f ? '!' : '-'))].join(',');
const placeSig = (img) => `${img.attempt || 0}|${seqOf(img)?.kind || ''}${fuseSig(img) ? `|${fuseSig(img)}` : ''}`;
const touched = (chip) => !chip || chip.src !== 'ai' || chip.userConfirmed || chip.userMoved;
const keepText = (old, row) => (old?.ai?.text && row.ai && !row.ai.text && old.attempt === row.attempt ? { ...row, ai: { ...row.ai, text: old.ai.text } } : row);

const INFO_FIELDS = [
  ['so', 'Số chứng thư'],
  ['ngay', 'Ngày chứng thư (dd/mm/yyyy)'],
  ['don_vi', 'Đơn vị yêu cầu giám định'],
  ['cong_ty_yc', 'Tên công ty trong câu “Theo yêu cầu của …” (để trống = dùng đơn vị yêu cầu)'],
  ['ten_hang', 'Tên hàng'],
  ['so_luong', 'Số lượng (để trống = tự tính theo số thiết bị)'],
  ['noi_dung', 'Nội dung yêu cầu giám định', true],
  ['bao_bi', 'Bao bì', true],
  ['de_muc_kq', 'Đề mục bảng kết quả'],
  ['tinh_trang', 'Tình trạng', true],
  ['dia_diem', 'Địa điểm giám định', true],
  ['thoi_gian', 'Thời gian giám định'],
  ['gdv', 'Giám định viên'],
  ['giam_doc', 'Giám đốc'],
];

const KEY_INFO = ['so', 'ngay', 'don_vi', 'gdv'];
const autoCount = () => (S.cert.data.groups.length ? `Tự tính: ${pad2(S.cert.data.groups.length)} danh mục` : 'Tự tính sau khi có thiết bị');

function infoPlaceholder(k) {
  return k === 'so_luong' ? `placeholder="${esc(autoCount())}"` : '';
}

function infoField([k, label, area], attr = 'data-k') {
  const info = S.cert.data.info;
  return `<label class="field ${area ? 'wide' : ''}"><span>${esc(label)}</span>
    ${area ? `<textarea ${attr}="${k}" rows="2">${esc(info[k])}</textarea>` : `<input ${attr}="${k}" value="${esc(info[k] ?? '')}" ${infoPlaceholder(k)}>`}</label>`;
}

function noticeList(items, title = 'Cần kiểm tra') {
  const unique = [...new Set((items || []).filter(Boolean))];
  return unique.length ? `<details class="notice warnings"><summary>${esc(title)} · ${unique.length}</summary>
    <ul>${unique.map((s) => `<li>${esc(s)}</li>`).join('')}</ul></details>` : '';
}

function renderImportedFiles() {
  const box = $('#import-files');
  if (!box || !S.cert) return;
  const files = [...new Set(S.cert.data.groups.filter((g) => g.source?.file).map((g) => g.source.file))];
  box.innerHTML = files.map((file, i) => {
    const groups = S.cert.data.groups.filter((g) => g.source?.file === file);
    const nImg = S.images.filter((img) => groups.some((g) => g.id === img.group_id)).length;
    return `<div class="file-row">
      <span class="badge neutral">${groups.some(isDraftGroup) ? 'Chứng thư nháp' : groups[0].source.kind === 'cfg' ? 'Cấu hình' : 'Yêu cầu'}</span>
      <div class="grow"><b>${esc(file)}</b>
        <div class="small muted">${groups.length} thiết bị · ${nImg} ảnh</div></div>
      <button type="button" class="link-btn danger-text" data-del-file="${i}">Xoá file…</button>
    </div>`;
  }).join('');
  $$('[data-del-file]', box).forEach((b) => b.addEventListener('click', () => withBusy(b, 'Đang xoá…', () => deleteImportedFile(files[Number(b.dataset.delFile)]))));
}

async function deleteImportedFile(file) {
  const d = S.cert.data;
  const groups = d.groups.filter((g) => g.source?.file === file);
  const imgs = S.images.filter((img) => groups.some((g) => g.id === img.group_id));
  const msg = `<p>Sẽ xoá ${groups.length} thiết bị được tạo từ file này${imgs.length ? ` và <b>${imgs.length} ảnh</b> đã tải lên cho các thiết bị đó` : ''}. Không hoàn tác được.</p>`;
  if (!await ask(`Xoá file ${file}?`, msg, { ok: 'Xoá file', danger: true })) return;
  const ids = new Set(groups.map((g) => g.id));
  dropQueued((p) => ids.has(p.groupId));
  UP.origQueue = UP.origQueue.filter((j) => !imgs.some((i) => i.id === j.id));
  groups.forEach(resetGroupChips);
  d.groups = d.groups.filter((g) => !ids.has(g.id));
  S.images = S.images.filter((img) => !ids.has(img.group_id));
  await Promise.all([saveNow(), deleteImagesBulk(imgs)]);
  $$('#import-log [data-file]').forEach((el) => { if (el.dataset.file === file) el.remove(); });
  renderImportedFiles();
  toast(`Đã xoá ${file}. Thông tin chung (số chứng thư, đơn vị…) không bị xoá, sửa tay nếu cần.`);
}

// ---------------- certificate outline (review right after import) ----------------
// What the certificate will list, in order: main items (groups) and their sub-items (phu_kien).
// Levels are stored as the name prefix the importer and docgen use: none = part of the main device (cap 1),
// "- " = part of the part above (cap 2), "+ " = part of that (cap 3).

const MAX_UNITS = 500;
const accCap = (a) => (/^\+/.test((a.ten || '').trimStart()) ? 3 : /^[-–]/.test((a.ten || '').trimStart()) ? 2 : 1);
const setCap = (a, cap) => { a.ten = ['', '- ', '+ '][Math.max(1, Math.min(3, cap)) - 1] + accName(a); };

// the row plus every deeper row right under it
function accBlock(list, idx) {
  let end = idx + 1;
  while (end < list.length && accCap(list[end]) > accCap(list[idx])) end++;
  return [idx, end];
}

function moveAccBlock(list, idx, dir) {
  const cap = accCap(list[idx]);
  const [from, to] = accBlock(list, idx);
  if (dir < 0) {
    let p = from - 1;
    while (p >= 0 && accCap(list[p]) > cap) p--;
    if (p < 0 || accCap(list[p]) < cap) return false;
    list.splice(p, 0, ...list.splice(from, to - from));
  } else {
    if (to >= list.length || accCap(list[to]) < cap) return false;
    const [, end] = accBlock(list, to);
    const block = list.splice(from, to - from);
    list.splice(end - block.length, 0, ...block);
  }
  return true;
}

function normalizeCaps(item) {
  if (item?.phu_kien?.[0]) setCap(item.phu_kien[0], 1);
}

function olMutate(msg, fn) {
  const snap = snapshotCert();
  if (fn() === false) return;
  for (const g of S.cert.data.groups) { normalizeCaps(g.item); ensureCells(g); }
  save();
  renderOutline();
  renderImportedFiles();
  undoable(msg, snap, () => { renderOutline(); renderImportedFiles(); });
}

const newItem = (ten = '') => ({ key: '', ten_hang: ten, mo_ta: '', model: '', ky_ma_hieu: '', nhan_hieu: '', hang_sx: '', chu_so_huu: '', nuoc_sx: '', don_vi: 'cái', nhan_dien: '', phu_kien: [] });

function promoteAcc(g, idx) {
  const d = S.cert.data;
  const list = g.item.phu_kien;
  const [from, to] = accBlock(list, idx);
  const [acc, ...kids] = list.splice(from, to - from);
  const doc = acc._doc || {};
  const item = {
    ...newItem(accName(acc)), model: acc.model || doc.model || '', hang_sx: acc.hang || doc.hang || '', nuoc_sx: acc.nuoc || doc.nuoc || '',
    ky_ma_hieu: acc.ky_ma_hieu || '', don_vi: acc.don_vi || 'cái',
    phu_kien: kids.map((k) => { const c = { ...k, key: uid('a') }; setCap(c, accCap(k) - accCap(acc)); return c; }),
  };
  item.key = item.model || item.ten_hang;
  const units = Math.max(1, Math.round((Number(g.units) || 1) * (Number(acc.sl_moi_may) || 1)));
  const ng = { id: uid('g'), model_key: item.key, item, units, overrides: {}, cells: {}, tray: [] };
  if (g.source) ng.source = { file: g.source.file, stt: '', warnings: [] };
  d.groups.splice(d.groups.indexOf(g) + 1, 0, ng);
}

function demoteGroup(g, target) {
  const d = S.cert.data;
  const ratio = (Number(g.units) || 1) / (Number(target.units) || 1);
  const per = (n) => Math.round((Number(n) || 0) * ratio * 100) / 100;
  target.item ||= newItem('');
  target.item.phu_kien.push(
    { key: uid('a'), ten: g.item.ten_hang, ghi_chu: '', sl_moi_may: per(1), don_vi: g.item.don_vi || 'cái', co_tem: true,
      model: g.item.model, hang: g.item.hang_sx, nuoc: g.item.nuoc_sx, ky_ma_hieu: g.item.ky_ma_hieu || '', truong: TEM_FIELDS.slice(), nhan_dien: '', cong_thuc: '' },
    ...g.item.phu_kien.map((a) => { const c = { ...a, key: uid('a'), sl_moi_may: per(a.sl_moi_may) }; setCap(c, accCap(a) + 1); return c; }),
  );
  resetGroupChips(g);
  d.groups = d.groups.filter((x) => x !== g);
}

const canIndent = (list, idx) => idx > 0 && accCap(list[idx]) < 3 && accCap(list[idx]) <= accCap(list[idx - 1]);

const codesText = (x) => [x.ref && `REF: ${x.ref}`, x.lot && `LOT: ${x.lot}`].filter(Boolean).join(' · ');
const snNote = (x, g) => !(x.sn_doc || []).length ? '' : isDraftGroup(g || {})
  ? `<div class="sn-note small" title="SN ghi trong chứng thư nháp: in vào chứng thư khi ảnh chưa có SN cho dòng này; SN đọc từ ảnh được ưu tiên">SN theo chứng thư nháp: <span class="mono">${esc(x.sn_doc.join('; '))}</span></div>`
  : `<div class="sn-note small" title="Chỉ để giám sát viên đối chiếu với SN đọc từ ảnh, không in vào chứng thư">Ghi chú – SN theo yêu cầu: <span class="mono">${esc(x.sn_doc.join('; '))}</span></div>`;
const aiTem = (a) => a.co_tem && a.tem_src === 'ai' ? ' <span class="badge neutral" title="AI tự đánh dấu theo file yêu cầu, chưa ai xác nhận. Mục không tick vẫn được dò tem trong ảnh.">AI</span>' : '';

function outlineAccRow(g, a, idx, list) {
  const cap = accCap(a);
  const label = esc(accName(a) || 'mục phụ');
  const total = (Number(g.units) || 0) * (Number(a.sl_moi_may) || 0);
  return `<li class="ol-acc cap-${cap}" data-acc="${esc(a.key)}">
    <span class="handle" title="Kéo để sắp xếp" aria-hidden="true">${icon('grip')}</span>
    <input class="ol-name" data-a="ten" value="${esc(accName(a))}" aria-label="Tên mục ${cap > 1 ? `con cấp ${cap}` : "phụ"} ${idx + 1}" placeholder="Tên mục phụ">
    <span class="ol-q"><input type="number" class="compact" min="0" step="any" data-a="sl_moi_may" value="${esc(a.sl_moi_may)}" aria-label="Số lượng ${label} trên 1 ${esc(g.item.don_vi || 'máy')}" title="Số lượng trên 1 ${esc(g.item.don_vi || 'máy')}">
      <input class="compact ol-unit" data-a="don_vi" value="${esc(a.don_vi)}" aria-label="Đơn vị ${label}"></span>
    <span class="ol-total small muted" data-total>= ${esc(String(total))}</span>
    <label class="ol-tem small" title="Ghi thông tin có trên tem, không bắt buộc có SN"><input type="checkbox" data-a="co_tem" ${a.co_tem ? 'checked' : ''}> Có tem${aiTem(a)}</label>${a.tich_hop ? ' <span class="badge neutral small" title="Chứng thư nháp ghi là tích hợp / thuộc máy chính: không có tem riêng, không cần SN">thuộc máy chính</span>' : ''}
    <span class="ol-tools">
      <button type="button" class="icon-btn" data-acc-act="out" ${cap === 1 ? 'disabled' : ''} title="Lên 1 cấp (Alt+←)" aria-label="Lên 1 cấp: ${label}">${icon('outdent')}</button>
      <button type="button" class="icon-btn" data-acc-act="in" ${canIndent(list, idx) ? '' : 'disabled'} title="Thành mục con của dòng trên (Alt+→)" aria-label="Thành mục con: ${label}">${icon('indent')}</button>
      <span class="menu">
        <button type="button" class="icon-btn" data-menu aria-haspopup="true" aria-expanded="false" aria-label="Thao tác khác cho ${label}">${icon('more')}</button>
        <span class="menu-pop" role="menu" hidden>
          <button type="button" role="menuitem" data-acc-act="up" ${idx === 0 ? 'disabled' : ''}>${icon('up')} Đưa lên (Alt+↑)</button>
          <button type="button" role="menuitem" data-acc-act="down" ${idx === list.length - 1 ? 'disabled' : ''}>${icon('down')} Đưa xuống (Alt+↓)</button>
          <button type="button" role="menuitem" data-acc-act="promote">${icon('outdent')} Tách thành mục chính</button>
          <button type="button" role="menuitem" class="danger-text" data-acc-act="del">Xoá mục này</button>
        </span>
      </span>
    </span>
  </li>`;
}

function outlineGroup(g, i, n) {
  const item = g.item || newItem('');
  const warns = g.source?.warnings || [];
  const nImg = S.images.filter((img) => img.group_id === g.id).length;
  return `<section class="ol-group" data-og="${g.id}" aria-labelledby="og-${g.id}">
    <div class="ol-main">
      <span class="ol-stt" id="og-${g.id}" title="${g.source?.stt ? `STT ${esc(g.source.stt)} trong file yêu cầu` : ''}">${pad2(i + 1)}</span>
      <input class="ol-name ol-title" data-f="ten_hang" value="${esc(item.ten_hang)}" aria-label="Tên mục chính ${pad2(i + 1)}" placeholder="Tên thiết bị chính">
      <span class="ol-q"><input type="number" class="compact" min="1" max="${MAX_UNITS}" data-f="units" value="${esc(g.units)}" aria-label="Số lượng mục chính ${pad2(i + 1)}">
        <input class="compact ol-unit" data-f="don_vi" value="${esc(item.don_vi)}" aria-label="Đơn vị mục chính ${pad2(i + 1)}"></span>
      <span class="ol-tools">
        <button type="button" class="icon-btn" data-og-act="up" ${i === 0 ? 'disabled' : ''} title="Đưa mục chính lên" aria-label="Đưa mục ${pad2(i + 1)} lên">${icon('up')}</button>
        <button type="button" class="icon-btn" data-og-act="down" ${i === n - 1 ? 'disabled' : ''} title="Đưa mục chính xuống" aria-label="Đưa mục ${pad2(i + 1)} xuống">${icon('down')}</button>
        <span class="menu">
          <button type="button" class="icon-btn" data-menu aria-haspopup="true" aria-expanded="false" aria-label="Thao tác khác cho mục ${pad2(i + 1)}">${icon('more')}</button>
          <span class="menu-pop" role="menu" hidden>
            <button type="button" role="menuitem" data-og-act="add-acc">${icon('plus')} Thêm mục phụ</button>
            <button type="button" role="menuitem" data-og-act="demote" ${n < 2 ? 'disabled' : ''}>${icon('indent')} Chuyển thành mục phụ của mục khác…</button>
            <button type="button" role="menuitem" class="danger-text" data-og-act="del">Xoá mục chính…</button>
          </span>
        </span>
      </span>
    </div>
    <div class="ol-meta">
      ${['model', 'hang_sx', 'nuoc_sx'].map((k) => `<label><span>${{ model: 'Model', hang_sx: 'Hãng', nuoc_sx: 'Nước' }[k]}</span><input class="compact" data-f="${k}" value="${esc(item[k])}"></label>`).join('')}
      ${nImg ? `<span class="small muted">${icon('image')} ${nImg} ảnh</span>` : ''}
    </div>
    ${noticeList(warns)}
    <ol class="ol-accs" data-accs="${g.id}" aria-label="Mục phụ của mục ${pad2(i + 1)}">${item.phu_kien.map((a, idx, list) => outlineAccRow(g, a, idx, list)).join('')}</ol>
    <button type="button" class="link-btn small" data-og-act="add-acc">${icon('plus')} Thêm mục phụ</button>
  </section>`;
}

function renderOutline() {
  const box = $('#outline');
  if (!box || !S.cert) return;
  const d = S.cert.data;
  box.hidden = !d.groups.length;
  if (!d.groups.length) { box.innerHTML = ''; return; }
  const nAcc = d.groups.reduce((s, g) => s + (g.item?.phu_kien.length || 0), 0);
  box.innerHTML = `
    <div class="row spread"><h2 id="outline-h" tabindex="-1">Nội dung chứng thư</h2><span class="small muted">${d.groups.length} mục chính · ${nAcc} mục phụ</span></div>
    <details class="plain"><summary>Cách sắp xếp danh mục</summary>
      <p class="small muted">Kéo ${icon('grip')} để đổi thứ tự, dùng ${icon('indent')} / ${icon('outdent')} để đổi cấp hoặc ${icon('more')} để tách, gộp, xoá. Phím tắt: Alt + phím mũi tên.</p></details>
    ${d.groups.map((g, i) => outlineGroup(g, i, d.groups.length)).join('')}
    <button type="button" class="ghost" id="ol-add-group">${icon('plus')} Thêm mục chính</button>`;
  bindOutline(box);
  pickOutline(box);
  if (S.focusOutline) {
    S.focusOutline = false;
    $('#outline-h', box).focus({ preventScroll: true });
    box.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
  }
}

function bindOutline(box) {
  const d = S.cert.data;
  const groupOf = (el) => d.groups.find((g) => g.id === el.closest('[data-og]')?.dataset.og);
  bindMenus(box);
  $('#ol-add-group', box).addEventListener('click', () => {
    olMutate('Đã thêm mục chính', () => { d.groups.push({ id: uid('g'), model_key: '', item: newItem(''), units: 1, overrides: {}, cells: {}, tray: [] }); });
    $$('.ol-group:last-of-type .ol-title', box).pop()?.focus();
  });
  $$('[data-f]', box).forEach((el) => el.addEventListener(el.type === 'number' ? 'change' : 'input', () => {
    const g = groupOf(el);
    g.item ||= newItem('');
    if (el.dataset.f === 'units') {
      const used = Math.max(0, ...S.images.filter((i) => i.group_id === g.id).map((i) => i.unit + 1));
      const n = Math.max(1, Math.min(MAX_UNITS, Math.trunc(Number(el.value)) || 1));
      if (n < used) { el.value = g.units; return toast(`Máy ${used} đang có ảnh, xoá ảnh trước khi giảm số lượng.`, true); }
      g.units = n;
      ensureCells(g);
      $$('[data-acc]', el.closest('[data-og]')).forEach((li) => {
        const a = g.item.phu_kien.find((x) => x.key === li.dataset.acc);
        if (a) $('[data-total]', li).textContent = `= ${g.units * (Number(a.sl_moi_may) || 0)}`;
      });
    } else {
      g.item[el.dataset.f] = el.value;
      if (el.dataset.f === 'model' && !g.model_key) g.item.key = el.value;
    }
    save();
  }));
  $$('[data-a]', box).forEach((el) => el.addEventListener(el.type === 'checkbox' || el.type === 'number' ? 'change' : 'input', () => {
    const g = groupOf(el);
    const a = g.item.phu_kien.find((x) => x.key === el.closest('[data-acc]').dataset.acc);
    const f = el.dataset.a;
    if (f === 'co_tem') {
      a.co_tem = el.checked;
      a.tem_src = 'user';
      if (a.co_tem) {
        a.truong ||= TEM_FIELDS.slice();
        if (a._doc) { Object.assign(a, a._doc); delete a._doc; }
      }
      ensureCells(g);
    } else if (f === 'sl_moi_may') {
      a.sl_moi_may = Number(el.value) || 0;
      $('[data-total]', el.closest('[data-acc]')).textContent = `= ${(Number(g.units) || 0) * a.sl_moi_may}`;
      ensureCells(g);
    } else if (f === 'ten') {
      { const cap = accCap(a); a.ten = el.value; setCap(a, cap); }
    } else {
      a[f] = el.value;
    }
    save();
  }));
  $$('[data-og-act]', box).forEach((b) => b.addEventListener('click', async () => {
    const g = groupOf(b);
    const i = d.groups.indexOf(g);
    const act = b.dataset.ogAct;
    if (act === 'up' || act === 'down') {
      const j = act === 'up' ? i - 1 : i + 1;
      olMutate(`Đã đổi thứ tự mục ${pad2(i + 1)}`, () => { [d.groups[i], d.groups[j]] = [d.groups[j], d.groups[i]]; });
      $(`[data-og="${g.id}"] [data-og-act="${act}"]:not([disabled])`, box)?.focus();
    } else if (act === 'add-acc') {
      const a = { key: uid('a'), ten: '', ghi_chu: '', sl_moi_may: 1, don_vi: 'cái', co_tem: false, cong_thuc: '', ky_ma_hieu: '' };
      olMutate('Đã thêm mục phụ', () => { g.item ||= newItem(''); g.item.phu_kien.push(a); });
      $(`[data-og="${g.id}"] [data-acc="${a.key}"] .ol-name`, box)?.focus();
    } else if (act === 'del') {
      const snap = snapshotCert();
      const hadImages = S.images.some((img) => img.group_id === g.id);
      if (await deleteGroup(g)) {
        renderOutline();
        renderImportedFiles();
        renderSide();
        if (!hadImages) undoable('Đã xoá mục chính', snap, () => { renderOutline(); renderImportedFiles(); });
      }
    } else if (act === 'demote') {
      if (S.images.some((img) => img.group_id === g.id)) return toast('Mục này đã có ảnh tem – xoá ảnh ở bước 2 trước khi chuyển thành mục phụ.', true);
      const others = d.groups.filter((x) => x !== g);
      const body = dialog(`<h2>Chuyển “${esc(g.item?.ten_hang || 'mục này')}” thành mục phụ</h2>
        <label class="field"><span>Đưa vào mục chính</span><select id="demote-to">${others.map((x) => `<option value="${x.id}" ${d.groups.indexOf(x) === i - 1 ? 'selected' : ''}>${pad2(d.groups.indexOf(x) + 1)} · ${esc(x.item?.ten_hang || '')}</option>`).join('')}</select></label>
        <p class="small muted">Các mục phụ hiện có của nó thành mục con (cấp 2). Số lượng được quy đổi theo số máy của mục chính mới.</p>
        <div class="row dlg-actions"><button type="button" class="ghost" data-x>Huỷ</button><button type="button" data-ok>Chuyển</button></div>`, 'narrow');
      $('[data-x]', body).addEventListener('click', closeDialog);
      $('[data-ok]', body).addEventListener('click', () => {
        const target = d.groups.find((x) => x.id === $('#demote-to', body).value);
        closeDialog();
        olMutate('Đã chuyển thành mục phụ', () => demoteGroup(g, target));
      });
    }
  }));
  const accAct = (el, act) => {
    const g = groupOf(el);
    const list = g.item.phu_kien;
    const key = el.closest('[data-acc]').dataset.acc;
    const idx = list.findIndex((x) => x.key === key);
    const a = list[idx];
    const refocus = () => $(`[data-og="${g.id}"] [data-acc="${key}"] .ol-name`, box)?.focus();
    // a level change moves the row together with everything nested under it
    const shift = (by) => { const [from, to] = accBlock(list, idx); list.slice(from, to).forEach((k) => setCap(k, accCap(k) + by)); };
    if (act === 'in' && canIndent(list, idx)) {
      if (list.slice(...accBlock(list, idx)).some((k) => accCap(k) === 3)) return toast('Tối đa 3 cấp: dòng này đã có mục con cấp cuối.', true);
      olMutate('Đã đổi thành mục con của dòng trên', () => shift(1));
    } else if (act === 'out' && accCap(a) > 1) {
      olMutate('Đã đưa lên 1 cấp', () => shift(-1));
    } else if (act === 'up' || act === 'down') {
      if (!moveAccBlock(clone(list), idx, act === 'up' ? -1 : 1)) return announce('Không di chuyển được: đã ở đầu/cuối trong cùng cấp');
      olMutate('Đã đổi thứ tự', () => moveAccBlock(list, idx, act === 'up' ? -1 : 1));
    } else if (act === 'promote') {
      olMutate(`Đã tách “${accName(a)}” thành mục chính`, () => promoteAcc(g, idx));
      return;
    } else if (act === 'del') {
      olMutate(`Đã xoá “${accName(a) || 'mục phụ'}”`, () => {
        const [from, to] = accBlock(list, idx);
        list.slice(from + 1, to).forEach((k) => setCap(k, accCap(k) - 1));
        list.splice(idx, 1);
        delete g.overrides?.[key];
      });
      return;
    } else {
      return;
    }
    refocus();
  };
  $$('[data-acc-act]', box).forEach((b) => b.addEventListener('click', () => accAct(b, b.dataset.accAct)));
  $$('.ol-acc .ol-name', box).forEach((el) => el.addEventListener('keydown', (e) => {
    if (!e.altKey) return;
    const act = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'out', ArrowRight: 'in' }[e.key];
    if (!act) return;
    e.preventDefault();
    accAct(el, act);
  }));
  $$('.ol-accs', box).forEach((el) => Sortable.create(el, {
    group: 'outline-accs',
    handle: '.handle',
    animation: matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 150,
    ghostClass: 'sortable-ghost',
    onEnd: (e) => {
      if (e.from === e.to && e.oldIndex === e.newIndex) return;
      const from = d.groups.find((g) => g.id === e.from.dataset.accs);
      const to = d.groups.find((g) => g.id === e.to.dataset.accs);
      olMutate('Đã sắp xếp lại', () => {
        const [a] = from.item.phu_kien.splice(e.oldIndex, 1);
        if (from !== to) {
          to.item ||= newItem('');
          if (to.item.phu_kien.some((x) => x.key === a.key)) a.key = uid('a');
          a.sl_moi_may = Math.round((Number(a.sl_moi_may) || 0) * (Number(from.units) || 1) / (Number(to.units) || 1) * 100) / 100;
        }
        to.item.phu_kien.splice(e.newIndex, 0, a);
      });
    },
  }));
}

function renderInfo() {
  const info = S.cert.data.info;
  const hasFile = S.cert.data.groups.some((g) => g.source?.file) || S.cert.data.cfg_sources?.length;
  const append = S.view === 'append' && S.cert.status === 'draft';
  const uploader = `
    <div class="source-upload">
      ${dropZone('import-drop', 'Kéo thả hoặc chọn tệp Word', 'Yêu cầu giám định, chứng thư nháp hoặc bảng đáp ứng kỹ thuật', '.docx,.doc', true)}
      <div class="row spread small muted">
        <span>.docx, .doc · Tối đa 20 tệp</span>
        <label>Loại tệp
          <select id="source-kind">
            <option value="auto">Tự nhận diện</option>
            <option value="documents">Yêu cầu hoặc chứng thư nháp</option>
            <option value="cfg">Bảng đáp ứng kỹ thuật</option>
          </select>
        </label>
      </div>
    </div>`;
  $('#step').innerHTML = `
    <section class="card" aria-labelledby="source-title">
      <div class="row spread"><h2 id="source-title">${append ? 'Bổ sung yêu cầu giám định' : hasFile ? 'Hồ sơ đã tải lên' : 'Tải hồ sơ giám định'}</h2>
        ${append ? `<a href="#/cert/${S.cert.id}/1">Quay lại bản nháp</a>` : S.cert.data.groups.length && S.cert.status === 'draft' ? `<a class="btn ghost small" href="#/cert/${S.cert.id}/append">${icon('plus')} Bổ sung yêu cầu</a>` : ''}
      </div>
      ${append ? dropZone('append-drop', 'Chọn hoặc kéo thả yêu cầu giám định (.docx, .doc)', 'Thêm thiết bị vào cuối danh sách. Giữ nguyên ảnh và dữ liệu đã nhập.', '.docx,.doc', true)
        : hasFile ? '' : uploader}
      <div id="import-files"></div>
      ${append ? '' : cfgStartCard()}
      ${hasFile && !append ? `<details class="plain"><summary>Nhập hoặc đối chiếu tệp khác</summary>${uploader}</details>` : ''}
      <div id="import-log" aria-live="polite"></div>
    </section>
    <section class="card" aria-labelledby="cert-info-title">
      <div class="card-head"><h2 id="cert-info-title">Thông tin bổ sung cho chứng thư</h2></div>
      <div class="grid two-col">${INFO_FIELDS.filter(([k]) => KEY_INFO.includes(k)).map((f) => infoField(f)).join('')}</div>
    </section>
    <section class="card review" id="review" hidden></section>
    <section class="card outline" id="outline" hidden></section>
    <details class="card section">
      <summary><h2>Nội dung và điều kiện giám định</h2></summary>
      <div class="grid two">${INFO_FIELDS.filter(([k]) => !KEY_INFO.includes(k)).map((f) => infoField(f)).join('')}</div>
    </details>
    <div class="actionbar"><span></span><a class="btn" href="#/cert/${S.cert.id}/2">Tiếp tục: thiết bị & ảnh ${icon('right')}</a></div>`;
  $$('[data-k]').forEach((el) => el.addEventListener('input', () => {
    info[el.dataset.k] = el.value;
    save();
  }));
  if (!append) {
    const receive = (src) => importFiles([...src.files], $('#source-kind').value);
    bindDrop($('#import-drop'), receive, receive);
  }
  if (append) {
    const add = (src) => importRequests([...src.files], 'append');
    bindDrop($('#append-drop'), add, add);
  }
  renderImportedFiles();
  renderReviews();
  renderOutline();
}

function cfgStartCard() {
  const d = S.cert.data;
  const draft = d.cfg_draft;
  if (!draft && !d.cfg_sources?.length) return '';
  const rows = draft ? draft.machines.reduce((n, m) => n + cfgFlat(m.children).length, 0) : 0;
  const status = draft
    ? `${draft.machines.map((m) => esc(`STT ${m.stt}`)).join(', ')} · ${rows} dòng cung cấp${draft.unplaced?.length ? ` · <span class="danger-text">${draft.unplaced.length} dòng cần xếp</span>` : ''}`
    : `${d.cfg_sources.length} tệp · Chưa chọn thiết bị`;
  return `<div class="file-row" id="cfg-start">
      <div class="grow"><b>Bảng đáp ứng kỹ thuật</b><div class="small muted">${status}</div></div>
      <a class="btn ghost small" href="#/cert/${S.cert.id}/cfg">${draft ? 'Xem và sửa cấu hình' : 'Chọn thiết bị'}</a>
    </div>`;
}

function dropZone(id, title, sub, accept, multiple, extra = '', folderFirst = false) {
  const images = accept.includes('image');
  return `<div class="drop" ${id ? `id="${id}"` : ''} role="button" tabindex="0" ${extra}>
    ${id === 'import-drop' ? icon('upload') : ''}<b>${title}</b><span class="small muted">${sub}</span>
    <input type="file" ${folderFirst ? 'webkitdirectory' : `accept="${accept}"`} ${multiple ? 'multiple' : ''} tabindex="-1" aria-hidden="true"></div>
    ${images ? `<div class="drop-extra"><button type="button" class="link-btn small" data-pick-folder>${icon(folderFirst ? 'image' : 'catalog')}${folderFirst ? 'Chọn ảnh lẻ' : 'Chọn thư mục ảnh'}</button>
      <input type="file" data-dir ${folderFirst ? `accept="${accept}"` : 'webkitdirectory'} multiple tabindex="-1" aria-hidden="true" hidden></div>` : ''}`;
}

const IMAGE_FILE = /\.(jpe?g|png|heic|heif|webp|gif|bmp|tiff?)$/i;

// long files take minutes and proxies cut a request at ~100 s, so the server reads in the background and we poll
async function importJob(certId, fd, onTick, compare = false) {
  S.importing = (S.importing || 0) + 1;
  try {
    for (let submit = 0; ; submit++) {
      const { job } = await xhr('POST', `/api/certs/${certId}/import?background=1${compare ? '&compare=1' : ''}`, fd);
      let misses = 0;
      for (;;) {
        await new Promise((r) => setTimeout(r, 2000));
        let st;
        try {
          st = await api(`/api/import-jobs/${job}`);
          misses = 0;
        } catch (e) {
          if (e.status === 404 && submit < 2) break; // job lost on the server: send the file again
          if (e.status === 404 || ++misses > 30) throw e;
          onTick({ offline: true });
          continue;
        }
        if (st.status === 'done') return st.result;
        if (st.status === 'error') throw Object.assign(new Error(st.detail), { status: st.code });
        onTick(st);
      }
    }
  } finally {
    S.importing--;
  }
}

function importStatus(name, st) {
  if (st.offline) return `${name}: mất kết nối tới server, đang thử lại…`;
  const pct = Math.round((st.progress || 0) * 100);
  const again = st.attempt > 1 ? ` (đọc lại lần ${st.attempt})` : '';
  return pct
    ? `AI đang đọc ${name}… ${pct}%${again} · ${st.elapsed} giây`
    : `AI đang đọc ${name}… ${st.elapsed} giây${st.elapsed > 20 ? ' – file dài, có thể mất vài phút' : ''}`;
}

// resolves 'merge' | 'split', or null when the dialog is closed
function askImportMode(count, busy) {
  return new Promise((resolve) => {
    let answered = false;
    const so = S.cert.data.info.so;
    const body = dialog(`
      <h2>${busy ? 'Chứng thư này đã có thiết bị' : `Import ${count} file yêu cầu`}</h2>
      <div class="ask-body">
        <p>${busy ? `Thêm ${count > 1 ? `${count} file` : 'file'} vào chứng thư đang mở hay tạo chứng thư riêng?` : 'Gộp các file thành một chứng thư hay mỗi file một chứng thư?'}</p>
        <p class="small muted">Khi gộp, giữ thông tin chung của ${busy ? 'chứng thư đang mở' : 'tệp đầu tiên'}.</p>
      </div>
      <div class="row dlg-actions"><button type="button" class="ghost" data-mode="">Huỷ</button>
        <button type="button" class="ghost" data-mode="split">Mỗi file một chứng thư</button>
        <button type="button" data-mode="merge">${busy ? `Gộp vào chứng thư ${esc(so || 'đang mở')}` : 'Gộp thành 1 chứng thư'}</button></div>`, 'narrow');
    $('[data-mode="merge"]', body).focus();
    $$('[data-mode]', body).forEach((b) => b.addEventListener('click', () => { answered = true; closeDialog(); resolve(b.dataset.mode || null); }));
    $('#dialog').addEventListener('close', () => { if (!answered) resolve(null); }, { once: true });
  });
}

// Explicit append never creates a certificate, replaces a group or changes a completed draft.
async function importRequests(files, forced) {
  files = files.filter((f) => /\.docx?$/i.test(f.name));
  if (!files.length) return toast('Chỉ hỗ trợ file Word .docx hoặc .doc', true);
  const current = S.cert;
  const names = files.map((f) => f.name);
  const busy = current.data.groups.length > 0;
  let mode = forced || 'split';
  if (!forced && (files.length > 1 || busy)) {
    mode = await askImportMode(files.length, busy);
    if (!mode || S.cert !== current) return;
  }
  const append = mode === 'append' || (mode === 'merge' && busy);
  if (append && current.status !== 'draft') return toast('Chỉ có thể bổ sung vào bản nháp.', true);
  if (current.appending || S.importing) return toast('Đang đọc yêu cầu. Vui lòng đợi.', true);
  const fileKey = (s) => (s || '').normalize('NFC').trim().toLowerCase();
  if (append) {
    const used = new Set(current.data.groups.map((g) => fileKey(g.source?.file)));
    for (const name of names) {
      if (used.has(fileKey(name))) return toast(`Trùng tên tệp “${name}”. Hãy kiểm tra hoặc đổi tên trước khi bổ sung.`, true);
      used.add(fileKey(name));
    }
    current.appending = true;
  }
  const log = $('#import-log');
  const created = [];
  let failed = 0;
  for (const file of files) {
    if (append && S.cert !== current) break;
    const line = document.createElement('div');
    line.className = 'small';
    line.textContent = `AI đang đọc ${file.name}…`;
    log.prepend(line);
    let cert = null;
    try {
      const groups = current.data.groups;
      const fits = append || mode === 'merge' || (!groups.length && !created.includes(current));
      cert = current;
      if (!fits) {
        cert = await api('/api/certs', { method: 'POST' });
        for (const [k, v] of Object.entries(current.data.info)) if (!INFO_FROM_FILE.includes(k)) cert.data.info[k] = v;
      }
      const d = cert.data;
      d.groups ||= [];
      const fd = new FormData();
      fd.append('file', file, file.name);
      const res = await importJob(cert.id, fd, (st) => { line.textContent = importStatus(file.name, st); });
      if (res.kind === 'draft') throw new Error('Đây là chứng thư nháp. Hãy chọn file yêu cầu giám định.');
      if (!res.groups?.length) throw new Error('Không tìm thấy thiết bị trong yêu cầu.');
      if (append && S.cert !== current) throw new Error('Đã đổi chứng thư. Yêu cầu chưa được thêm.');
      const differs = [], additions = {};
      for (const [k, v] of Object.entries(res.info)) {
        if (v && !d.info[k]) additions[k] = v;
        else if (v && INFO_FROM_FILE.includes(k) && plainText(v) !== plainText(d.info[k])) {
          differs.push(`${INFO_FIELDS.find(([f]) => f === k)?.[1] || k}: file ghi “${v}”, chứng thư giữ “${d.info[k]}”`);
        }
      }
      res.warnings = [...(res.warnings || []), ...differs];
      const incoming = res.groups.map((ig) => {
        const g = {
          id: uid('g'), model_key: ig.catalog_key || ig.item.key, item: ig.item, units: ig.units,
          source: { kind: 'request', file: res.filename, stt: ig.stt, warnings: res.warnings, ...(res.doc ? { doc: res.doc } : {}) }, overrides: {}, cells: {}, tray: [],
          ai0: { units: ig.units, item: structuredClone(ig.item) },
        };
        ensureCells(g);
        return g;
      });
      const oldInfo = { ...d.info };
      Object.assign(d.info, additions);
      d.groups.push(...incoming);
      try {
        if (S.cert === cert) await saveNow({ strict: true });
        else await api(`/api/certs/${cert.id}`, { method: 'PUT', json: d });
      } catch (error) {
        d.groups = d.groups.filter((g) => !incoming.includes(g));
        for (const [k, v] of Object.entries(additions)) if (d.info[k] === v) d.info[k] = oldInfo[k];
        throw error;
      }
      if (!created.includes(cert)) created.push(cert);
      if (S.cert === cert) {
        line.dataset.file = res.filename;
        renderImportedFiles();
      }
      const where = cert === current
        ? 'vào chứng thư này'
        : `thành <a href="#/cert/${cert.id}/1">chứng thư mới ${esc(d.info.so || '(chưa có số)')}</a>`;
      line.innerHTML = `<span class="success-text">Đã thêm ${res.groups.length} thiết bị ${where}.</span>${noticeList(res.warnings)}`;
    } catch (e) {
      failed++;
      line.innerHTML = `<span class="danger-text">Không thể nhập ${esc(file.name)}: ${esc(e.message)}</span>`;
      if (cert && cert !== current && !created.includes(cert)) {
        await api(`/api/certs/${cert.id}`, { method: 'DELETE' }).catch(() => {});
      }
    }
  }
  if (append) delete current.appending;
  const fresh = created.filter((c) => c !== current);
  const others = fresh.length;
  if (created.length && !failed) S.focusOutline = true;
  if (S.cert !== current || !created.length) return;
  if (fresh.length && !created.includes(current)) {
    toast(fresh.length > 1
      ? `Đã tạo ${fresh.length} chứng thư mới, mỗi file một chứng thư. Đang mở chứng thư của file đầu tiên.`
      : 'Đã tạo chứng thư mới.');
    location.hash = `#/cert/${fresh[0].id}/1`;
    return;
  }
  const logHtml = $('#import-log')?.innerHTML || '';
  if (S.view === 'append') history.replaceState(null, '', `#/cert/${current.id}/1`);
  await openCert(current.id, 1);
  if ($('#import-log')) $('#import-log').innerHTML = logHtml;
  if (failed) toast(`${failed} tệp chưa được nhập. Xem chi tiết bên dưới.`, true);
  else toast(others ? `Đã tạo thêm ${others} chứng thư.` : append ? 'Đã bổ sung yêu cầu vào bản nháp.' : 'Đã nhập yêu cầu.');
}

// ---------------- draft certificates ----------------
// A draft certificate (a Word file already in the certificate layout) is read as is by the server, no AI: its data is the
// truth, its SNs are the expected SNs. Dropped with its request, the request is still read by the AI and compared field by
// field with the draft (the pair is kept on the server, text only, to improve the AI); the certificate keeps the draft data.

const PAIR_MIN = 0.35;
const isDraftGroup = (g) => g.source?.kind === 'draft';

let pendingConfig = null;

async function importFiles(files, mode = 'auto') {
  files = files.filter((f) => /\.docx?$/i.test(f.name) && !f.name.startsWith('~$'));
  if (!files.length) return toast('Chỉ hỗ trợ file Word .docx hoặc .doc', true);
  if (files.length > 20) return toast('Chọn tối đa 20 tệp mỗi lần.', true);
  if (S.importing || S.cert.appending) return toast('Đang đọc hồ sơ. Vui lòng đợi.', true);
  const current = S.cert;
  const source = $('#import-drop');
  const openConfig = () => {
    pendingConfig = { cert: current, files };
    location.hash = `#/cert/${current.id}/cfg`;
  };
  if (mode === 'cfg') return openConfig();
  const fd = new FormData();
  files.forEach((f) => fd.append('files', f, f.name));
  let det = null;
  const progress = document.createElement('div');
  progress.className = 'small muted';
  progress.textContent = `Đang nhận diện ${files.length} tệp…`;
  $('#import-log').prepend(progress);
  S.importing = (S.importing || 0) + 1;
  try {
    det = await xhr('POST', `/api/certs/${current.id}/detect`, fd);
  } catch {
    if (source.isConnected) toast('Chưa nhận diện được hồ sơ. Vui lòng thử lại.', true);
    return;
  } finally {
    S.importing--;
    progress.remove();
  }
  if (S.cert !== current || !source.isConnected) return;
  if (mode === 'auto' && det.files.some(f => f.configuration)) {
    if (det.files.every(f => f.configuration)) return openConfig();
    return toast('Hãy tải bảng đáp ứng kỹ thuật riêng với yêu cầu và chứng thư nháp.', true);
  }
  const drafts = det.files.map((f, i) => (f.kind === 'draft' && !f.error ? i : -1)).filter((i) => i >= 0);
  const requests = det.files.map((f, i) => (f.kind === 'draft' ? -1 : i)).filter((i) => i >= 0);
  if (!drafts.length) {
    const near = det.cert.draft ? requests.filter((i) => (det.files[i].cert_score || 0) >= PAIR_MIN) : [];
    if (!near.length) return importRequests(files);
    const choice = await askDraftMode('request', near.map((i) => files[i].name));
    if (!choice) return;
    if (choice === 'split') return importRequests(files, 'split');
    if (choice === 'append') return importRequests(files, 'append');
    await compareWithCert(current, near.map((i) => files[i]));
    const rest = requests.filter((i) => !near.includes(i)).map((i) => files[i]);
    if (rest.length) await importRequests(rest, 'split');
    return;
  }
  let pairs = new Map(det.pairs.map((p) => [p.draft, p.request]));
  if (requests.length && det.ambiguous) {
    pairs = await askPairs(files, drafts, requests, pairs);
    if (!pairs) return;
  }
  const log = $('#import-log');
  const created = [];
  let target = current;
  let usedCurrent = false;
  for (const di of drafts) {
    const ri = pairs.get(di);
    const line = document.createElement('div');
    line.className = 'small';
    line.textContent = `Đang đọc chứng thư nháp ${files[di].name}…`;
    log?.prepend(line);
    const empty = !current.data.groups.length;
    const near = !empty && ri == null && !usedCurrent && (det.files[di].cert_score || 0) >= PAIR_MIN;
    const sameDevices = near && det.files[di].cert_kind === 'request' && !current.data.groups.some(isDraftGroup);
    const newer = near && det.files[di].cert_kind === 'draft';
    let replace = null;
    if (sameDevices || newer) {
      const choice = await askDraftMode(newer ? 'update' : 'draft', [files[di].name]);
      if (!choice) { line.remove(); continue; }
      if (choice !== 'split') replace = choice;
    }
    let cert = null;
    try {
      if (replace) {
        await replaceWithDraft(current, files[di], line, replace);
        usedCurrent = true;
        if (!created.includes(current)) created.push(current);
        continue;
      }
      cert = empty && !usedCurrent ? current : null;
      if (!cert) {
        cert = await api('/api/certs', { method: 'POST' });
        for (const [k, v] of Object.entries(current.data.info)) if (!INFO_FROM_FILE.includes(k)) cert.data.info[k] = v;
      } else usedCurrent = true;
      created.push(cert);
      target = cert;
      const res = await importJob(cert.id, oneFile(files[di]), () => {});
      const d = cert.data;
      const differs = applyDraftInfo(d, res.info);
      d.groups = res.groups.map((ig) => draftGroup(res, ig));
      d.groups.forEach(ensureCells);
      await putCert(cert);
      let review = null;
      if (ri != null) {
        line.textContent = `AI đang đọc ${files[ri].name} để đối chiếu với chứng thư nháp…`;
        const rq = await importJob(cert.id, oneFile(files[ri]), (st) => { line.textContent = importStatus(files[ri].name, st); }, true);
        review = rq.review;
        if (review) addReview(d, review);
        await putCert(cert);
      }
      line.dataset.file = res.filename;
      const where = cert === current ? 'vào chứng thư này' : `thành <a href="#/cert/${cert.id}/1">chứng thư mới ${esc(d.info.so || '(chưa có số)')}</a>`;
      const warns = [...res.warnings, ...differs];
      line.innerHTML = `<span class="success-text">Đã nhập ${res.groups.length} thiết bị ${where}.</span>
        ${noticeList([...warns, ...(ri != null && !review ? [`Không đối chiếu được với ${files[ri].name}.`] : [])])}`;
    } catch (e) {
      line.innerHTML = `<span class="danger-text">${icon('alert')} Không nhập được ${esc(files[di].name)}: ${esc(e.message)}</span>`;
      if (cert && created.includes(cert)) created.splice(created.indexOf(cert), 1);
      if (cert && cert !== current) await api(`/api/certs/${cert.id}`, { method: 'DELETE' }).catch(() => {});
      else if (cert === current) usedCurrent = false;
    }
  }
  const paired = new Set([...pairs.entries()].filter(([d]) => drafts.includes(d)).map(([, r]) => r));
  const rest = requests.filter((i) => !paired.has(i)).map((i) => files[i]);
  if (S.cert !== current) return toast('Import xong.');
  if (created.length) S.focusOutline = true;
  if (rest.length) {
    if (usedCurrent) await openCert(current.id, 1);
    return importRequests(rest);
  }
  const fresh = created.filter((c) => c !== current);
  if (fresh.length && !usedCurrent) {
    toast(fresh.length > 1 ? `Đã tạo ${fresh.length} chứng thư mới từ chứng thư nháp. Đang mở chứng thư đầu tiên.` : 'Đã tạo chứng thư mới từ chứng thư nháp.');
    location.hash = `#/cert/${fresh[0].id}/1`;
    return;
  }
  if (!created.length) return;
  const logHtml = $('#import-log')?.innerHTML || '';
  await openCert(current.id, 1);
  const l = $('#import-log');
  if (l) l.innerHTML = logHtml;
  toast(target.data.reviews?.length ? 'Đã đối chiếu với bản nháp.' : 'Đã nhập bản nháp.');
}

const oneFile = (file) => { const fd = new FormData(); fd.append('file', file, file.name); return fd; };

async function putCert(cert) {
  if (S.cert === cert) await saveNow();
  else await api(`/api/certs/${cert.id}`, { method: 'PUT', json: cert.data });
}

function draftGroup(res, ig, keep, keys = {}) {
  const item = ig.item;
  const overrides = {};
  for (const [k, v] of Object.entries(ig.overrides || {})) overrides[keys[k] || k] = { ...(keep?.overrides?.[keys[k] || k] || {}), ...v };
  for (const a of item.phu_kien) if (keys[a.key]) a.key = keys[a.key];
  return {
    id: keep?.id || uid('g'), model_key: ig.catalog_key || item.key || item.model || item.ky_ma_hieu || item.ten_hang, item, units: ig.units,
    source: { file: res.filename, stt: ig.stt, kind: 'draft', doc: res.doc, idx: ig.draft_index, warnings: res.warnings }, overrides,
    cells: keep?.cells || {}, tray: keep?.tray || [],
  };
}

// the draft is the truth for the general info too; differences with what the certificate had become warnings
function applyDraftInfo(d, info) {
  const differs = [];
  for (const [k, v] of Object.entries(info || {})) {
    if (!v) continue;
    if (d.info[k] && INFO_FROM_FILE.includes(k) && plainText(v) !== plainText(d.info[k])) {
      differs.push(`${INFO_FIELDS.find(([f]) => f === k)?.[1] || k}: chứng thư nháp ghi “${v}” (trước đó “${d.info[k]}”)`);
    }
    d.info[k] = v;
  }
  return differs;
}

function addReview(d, review) {
  const keep = ['pair', 'at', 'request_file', 'draft_file', 'summary'];
  const r = Object.fromEntries(keep.map((k) => [k, review[k]]));
  r.diffs = (review.diffs || []).slice(0, 400);
  d.reviews = [r, ...(d.reviews || []).filter((x) => x.pair !== r.pair)].slice(0, 5);
}

// A draft for the devices the open certificate was built from a request: its rows replace the request rows in place
// (same group ids and accessory keys, so the photos already sorted stay where they are).
// mode 'update': a newer version of the certificate's own draft – it becomes the base document; values read from the
// photos are written again where the new draft leaves them blank (conflicts are listed before export).
async function replaceWithDraft(cert, file, line, mode = 'replace') {
  const res = await importJob(cert.id, oneFile(file), () => {}, true);
  const d = cert.data;
  const review = mode === 'update' ? null : res.review;
  const map = (mode === 'update' ? res.remap : review?.map) || [];
  const byId = new Map(d.groups.map((g) => [g.id, g]));
  const used = new Set();
  const groups = res.groups.map((ig, j) => {
    const m = map.find((e) => e.draft === j);
    const keep = m?.group_id && !used.has(m.group_id) ? byId.get(m.group_id) : null;
    if (!keep) return draftGroup(res, ig);
    used.add(keep.id);
    const keys = {};
    const taken = new Set(Object.values(m.acc || {}));
    for (const a of ig.item.phu_kien) {
      if (m.acc?.[a.key]) keys[a.key] = m.acc[a.key];
      else if (taken.has(a.key)) { keys[a.key] = uid('a'); }
    }
    return draftGroup(res, ig, keep, keys);
  });
  const kept = [];
  const dropped = [];
  for (const g of d.groups) {
    if (used.has(g.id)) continue;
    const replaced = mode === 'update' ? isDraftGroup(g) : g.source?.file && !isDraftGroup(g);
    if (!replaced || S.images.some((i) => i.group_id === g.id)) kept.push(g);
    else dropped.push(g);
  }
  dropped.forEach(resetGroupChips);
  d.groups = [...groups, ...kept];
  d.groups.forEach(ensureCells);
  const differs = applyDraftInfo(d, res.info);
  if (review) addReview(d, review);
  await putCert(cert);
  const stray = kept.filter((g) => (mode === 'update' ? isDraftGroup(g) && g.source.doc !== res.doc : g.source?.file && !isDraftGroup(g)));
  const warns = [...res.warnings, ...differs, ...stray.map((g) => `Giữ lại “${g.item?.ten_hang || ''}” (STT ${g.source.stt || '?'}) của ${mode === 'update' ? 'bản nháp cũ' : 'file yêu cầu'} vì đã có ảnh – chứng thư nháp ${mode === 'update' ? 'mới ' : ''}không có dòng này.`)];
  line.dataset.file = res.filename;
  line.innerHTML = `<span class="success-text">${icon('check')}</span> <b>${esc(res.filename)}</b> <span class="badge info">Chứng thư nháp</span> ${mode === 'update'
    ? `đã thay bản nháp cũ: ${groups.length} danh mục, ảnh đã xếp giữ nguyên. SN đọc từ ảnh sẽ được ghi vào chỗ bản nháp mới còn trống – xem ở bước Xuất.`
    : `đã thay dữ liệu đọc từ yêu cầu: ${groups.length} danh mục, ảnh đã xếp giữ nguyên.`}
    ${review ? `<div class="small">Đối chiếu: AI đọc sai <b>${review.summary.errors}</b> mục (xem bảng đối chiếu).</div>` : ''}
    ${noticeList(warns)}`;
}

// requests for the devices of the open draft certificate: read by the AI only to compare, the certificate is not changed
async function compareWithCert(cert, files) {
  const log = $('#import-log');
  for (const file of files) {
    const line = document.createElement('div');
    line.className = 'small';
    line.textContent = `AI đang đọc ${file.name} để đối chiếu với chứng thư nháp…`;
    log?.prepend(line);
    try {
      const res = await importJob(cert.id, oneFile(file), (st) => { line.textContent = importStatus(file.name, st); }, true);
      if (!res.review) throw new Error('chứng thư không có dữ liệu từ chứng thư nháp để đối chiếu');
      addReview(cert.data, res.review);
      await putCert(cert);
      line.innerHTML = `<span class="success-text">${icon('check')}</span> <b>${esc(file.name)}</b> đã đối chiếu với chứng thư nháp: AI đọc sai <b>${res.review.summary.errors}</b> mục. Chứng thư giữ nguyên dữ liệu của chứng thư nháp.`;
    } catch (e) {
      line.innerHTML = `<span class="danger-text">${icon('alert')} Không đối chiếu được ${esc(file.name)}: ${esc(e.message)}</span>`;
    }
  }
  if (S.cert === cert) { renderReviews(); renderImportedFiles(); }
}

// kind 'request': requests dropped on a draft certificate; 'draft': a draft dropped on a certificate built from a request.
// resolves 'split' | 'compare' | 'replace', or null when closed
function askDraftMode(kind, names) {
  return new Promise((resolve) => {
    let answered = false;
    const list = names.map((n) => `<b>${esc(n)}</b>`).join(', ');
    const body = dialog(kind === 'update' ? `
      <h2>Bản nháp mới cho chứng thư này?</h2>
      <div class="ask-body"><p>${list} có cùng thiết bị với chứng thư nháp đang dùng.</p>
        <p class="small muted">Dùng bản mới để xuất Word và giữ ảnh đã xếp.</p></div>
      <div class="row dlg-actions"><button type="button" class="ghost" data-mode="">Huỷ</button>
        <button type="button" class="ghost" data-mode="split">Tạo chứng thư riêng</button>
        <button type="button" data-mode="update">Cập nhật bản nháp mới</button></div>` : kind === 'request' ? `
      <h2>Yêu cầu có thiết bị giống bản nháp</h2>
      <div class="ask-body"><p>${list}</p>
        <p class="small muted">Đối chiếu giữ nguyên danh sách. Bổ sung sẽ thêm thiết bị mới.</p></div>
      <div class="row dlg-actions"><button type="button" class="ghost" data-mode="">Huỷ</button>
        <button type="button" class="ghost" data-mode="split">Tạo mới</button>
        ${S.cert.status === 'draft' ? '<button type="button" class="ghost" data-mode="append">Bổ sung vào bản nháp</button>' : ''}
        <button type="button" data-mode="compare">Đối chiếu</button></div>` : `
      <h2>Chứng thư nháp cho chứng thư đang mở?</h2>
      <div class="ask-body"><p>${list} có cùng thiết bị với chứng thư đang mở (đọc từ file yêu cầu).</p>
        <p class="small muted">Dùng chứng thư nháp: thay dữ liệu AI đọc bằng dữ liệu của bản nháp (ảnh đã xếp giữ nguyên) và liệt kê các mục AI đọc sai.</p></div>
      <div class="row dlg-actions"><button type="button" class="ghost" data-mode="">Huỷ</button>
        <button type="button" class="ghost" data-mode="split">Tạo chứng thư riêng</button>
        <button type="button" data-mode="replace">Dùng chứng thư nháp &amp; đối chiếu</button></div>`, 'narrow');
    $('[data-mode]:last-child', body).focus();
    $$('[data-mode]', body).forEach((b) => b.addEventListener('click', () => { answered = true; closeDialog(); resolve(b.dataset.mode || null); }));
    $('#dialog').addEventListener('close', () => { if (!answered) resolve(null); }, { once: true });
  });
}

// which request each draft was written from, when the contents do not say clearly; resolves Map(draft → request) or null
function askPairs(files, drafts, requests, guess) {
  return new Promise((resolve) => {
    let answered = false;
    const body = dialog(`
      <h2>Ghép yêu cầu với chứng thư nháp</h2>
      <div class="ask-body"><p>Không chắc chứng thư nháp nào viết từ yêu cầu nào. Chọn file yêu cầu cho từng chứng thư nháp:</p>
        ${drafts.map((d) => `<label class="field"><span>${icon('edit')} ${esc(files[d].name)}</span>
          <select data-pair="${d}"><option value="">Không đối chiếu</option>
            ${requests.map((r) => `<option value="${r}" ${guess.get(d) === r ? 'selected' : ''}>${esc(files[r].name)}</option>`).join('')}</select></label>`).join('')}
        <p class="small muted">Yêu cầu không ghép với chứng thư nháp nào được import như bình thường (AI đọc).</p></div>
      <div class="row dlg-actions"><button type="button" class="ghost" data-ans="0">Huỷ</button><button type="button" data-ans="1">Import</button></div>`, 'narrow');
    $$('[data-ans]', body).forEach((b) => b.addEventListener('click', () => {
      if (b.dataset.ans === '1') {
        const picks = $$('[data-pair]', body).map((s) => [Number(s.dataset.pair), s.value === '' ? null : Number(s.value)]);
        const chosen = picks.filter(([, r]) => r != null).map(([, r]) => r);
        if (new Set(chosen).size !== chosen.length) return toast('Mỗi file yêu cầu chỉ ghép với một chứng thư nháp', true);
        answered = true;
        closeDialog();
        resolve(new Map(picks.filter(([, r]) => r != null)));
        return;
      }
      answered = true;
      closeDialog();
      resolve(null);
    }));
    $('#dialog').addEventListener('close', () => { if (!answered) resolve(null); }, { once: true });
  });
}

const DIFF_TYPES = {
  wrong: 'Đọc sai', missing: 'Bỏ sót', missing_row: 'Thiếu dòng', extra_row: 'Thừa dòng', wrong_field: 'Sai mục',
  lookalike: 'Nhầm ký tự giống nhau', extra: 'AI ghi thêm (bản nháp không in)',
};
const diffCounted = (x) => !x.absent && !x.outside && x.type !== 'lookalike' && x.type !== 'extra';
const diffType = (x) => (x.outside ? 'Thiết bị ngoài chứng thư nháp' : x.absent ? `${DIFF_TYPES[x.type] || x.type} – yêu cầu không ghi` : DIFF_TYPES[x.type] || x.type);

function diffTable(list) {
  return `<div class="table-scroll"><table class="list small review-table">
    <thead><tr><th scope="col">Dòng</th><th scope="col">Mục</th><th scope="col">AI đọc từ yêu cầu</th><th scope="col">Chứng thư nháp</th><th scope="col">Loại</th></tr></thead>
    <tbody>${list.map((x) => `<tr><td>${esc(x.row)}</td><td>${esc(x.label)}</td><td class="mono">${esc(x.ai) || '<span class="muted">–</span>'}</td>
      <td class="mono">${esc(x.draft) || '<span class="muted">–</span>'}</td><td>${esc(diffType(x))}</td></tr>`).join('')}</tbody></table></div>`;
}

function renderReviews() {
  const box = $('#review');
  if (!box || !S.cert) return;
  const list = S.cert.data.reviews || [];
  box.hidden = !list.length;
  box.innerHTML = list.map((r, n) => {
    const main = r.diffs.filter(diffCounted);
    const other = r.diffs.filter((x) => !diffCounted(x));
    return `<div class="review-block">
      <div class="review-head"><h2>Đối chiếu yêu cầu ↔ chứng thư nháp: ${main.length ? `AI đọc sai ${main.length} mục` : 'AI đọc đúng hết'}</h2>
        <button type="button" class="link-btn" data-review-close="${n}" aria-label="Ẩn kết quả đối chiếu ${esc(r.request_file)}">Ẩn</button></div>
      <p class="small muted">${esc(r.request_file)} ↔ ${esc(r.draft_file)}</p>
      ${main.length ? diffTable(main) : ''}
      ${other.length ? `<details class="plain"><summary class="small">Không tính là lỗi: ${other.length} mục (yêu cầu không ghi, AI ghi thêm, thiết bị ngoài chứng thư nháp)</summary>${diffTable(other)}</details>` : ''}
    </div>`;
  }).join('');
  $$('[data-review-close]', box).forEach((b) => b.addEventListener('click', () => {
    S.cert.data.reviews.splice(Number(b.dataset.reviewClose), 1);
    save();
    renderReviews();
  }));
}

const INFO_FROM_FILE = ['so', 'don_vi', 'ngay', 'cong_ty_yc'];
const plainText = (s) => String(s || '').toLowerCase().replace(/\s+/g, ' ').trim();

// ---------------- groups model ----------------

const MAIN_BODY_RE = /^(máy chính|thân máy|thiết bị chính|bộ máy chính|thân chính|máy chủ|main unit|main body)(?!\s*xác)(\s|$|[:(,-])/i;

function labeledRows(g) {
  if (!g.item) return [];
  const units = Number(g.units) || 0;
  return [
    { key: 'main', ten: `Máy chính ${g.item.model || ''}`.trim(), need: units },
    ...(g.item.phu_kien || []).filter((a) => a.co_tem && !MAIN_BODY_RE.test(accName(a))).map((a) => ({
      key: a.key,
      ten: accName(a) + (a.model ? ` (${a.model})` : ''),
      need: units * (Number(a.sl_moi_may) || 0),
    })),
  ];
}

const hasLabelData = c => !!(c?.ref || c?.lot || c?.year || c?.model || c?.maker || c?.country);
const labelTitle = c => c.sn || (c.ref && `REF ${c.ref}`) || (c.lot && `LOT ${c.lot}`) || c.model || c.year || c.maker || c.country || '';

function labelState(g, { key, need }, chips) {
  const labels = (g.cells?.[key] || []).flat().map(id => chips[id]).filter(Boolean);
  const count = new Set(labels.map(c => normSn(c.sn)).filter(Boolean)).size;
  const part = key === 'main' ? g.item : g.item.phu_kien.find(a => a.key === key);
  const serialized = count > 0 || !!part?.sn_doc?.some(Boolean);
  const seen = labels.some(hasLabelData) || g.facts?.[key]?.some(hasLabelData) || hasLabelData(g.overrides?.[key])
    || part?.ref || part?.lot || part?.nam || part?.nam_sx;
  return { count, serialized, done: serialized ? count === need : !!seen || !need };
}

function ensureCells(g) {
  g.cells ||= {};
  g.tray ||= [];
  g.overrides ||= {};
  const units = Math.max(0, Number(g.units) || 0);
  const keys = labeledRows(g).map((r) => r.key);
  for (const key of Object.keys(g.cells)) {
    if (!keys.includes(key)) {
      g.tray.push(...g.cells[key].flat());
      delete g.cells[key];
    }
  }
  for (const key of keys) {
    const cols = (g.cells[key] ||= []);
    while (cols.length < units) cols.push([]);
    if (cols.length > units) g.tray.push(...cols.splice(units).flat());
  }
}

function groupChipIds(g) {
  return [...Object.values(g.cells || {}).flat(2), ...(g.tray || [])];
}

function kindName(g, kind) {
  if (kind === 'main') return 'Máy chính';
  if (kind === 'other') return 'Thiết bị khác';
  if (kind === 'none') return 'Không có tem';
  const acc = (g?.item?.phu_kien || []).find((a) => a.key === kind);
  return acc ? accName(acc) : kind;
}

const normSn = (s) => (s || '').toUpperCase().replace(/[^0-9A-Z]/g, '');
const looseSn = (s) => normSn(s).replace(/O/g, '0').replace(/[IL]/g, '1').replace(/S/g, '5').replace(/B/g, '8').replace(/Z/g, '2');

function expectedModel(g, key) {
  const ov = g.overrides?.[key]?.model;
  if (ov) return ov;
  if (key === 'main') return g.item?.model || '';
  return (g.item?.phu_kien || []).find((a) => a.key === key)?.model || '';
}

function editDistance(a, b) {
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    prev = cur;
  }
  return prev[b.length];
}

function modelLike(read, expected) {
  const a = normSn(read), b = normSn(expected);
  if (!a || !b || a.includes(b) || b.includes(a)) return true;
  const tokens = (s) => s.toUpperCase().split(/[^0-9A-Z]+/).filter((t) => t.length >= 3 && /\d/.test(t));
  const ta = tokens(read), tb = tokens(expected);
  if (ta.some((x) => tb.some((y) => x.includes(y) || y.includes(x)))) return true;
  return editDistance(looseSn(a), looseSn(b)) <= Math.max(1, Math.floor(Math.min(a.length, b.length) * 0.25));
}

function rowModel(g, key, exceptId) {
  const models = (g.cells?.[key] || []).flat().map((id) => S.cert.data.chips[id])
    .filter((c) => c && c.id !== exceptId && c.sn && c.model).map((c) => c.model);
  const counts = {};
  for (const m of models) counts[normSn(m)] = (counts[normSn(m)] || 0) + 1;
  const [top, n] = Object.entries(counts).sort((a, b) => b[1] - a[1])[0] || [];
  return top && n >= 2 && n * 2 > models.length ? models.find((m) => normSn(m) === top) : '';
}

function wrongModel(g, chip, key) {
  const want = expectedModel(g, key) || rowModel(g, key, chip.id);
  if (!chip.model || !want || modelLike(chip.model, want)) return '';
  // The label may print the product code as Model. Only a unique exact REF
  // can clear this mismatch; never bypass a reviewer's explicit model.
  const read = normSn(chip.model);
  if (read.length >= 4 && !g.overrides?.[key]?.model) {
    const parts = [g.item, ...(g.item.phu_kien || [])];
    const hits = parts.filter((p) => String(p.ref || '').split(/[;,\n]+/).some((v) => normSn(v) === read));
    if (hits.length === 1 && (hits[0] === g.item ? 'main' : hits[0].key) === key) return '';
  }
  return want;
}

function pickColumn(g, key, unit) {
  const cols = g.cells[key] || [];
  if (unit >= 0) return unit < cols.length ? unit : -1;
  const acc = (g.item?.phu_kien || []).find((a) => a.key === key);
  const perUnit = key === 'main' ? 1 : Math.max(1, Math.round(Number(acc?.sl_moi_may) || 1));
  return cols.findIndex(c => new Set(c.map(id => normSn(S.cert.data.chips[id]?.sn)).filter(Boolean)).size < perUnit);
}

function chipRow(g, chipId) {
  for (const [key, cols] of Object.entries(g.cells || {})) if (cols.some((col) => col.includes(chipId))) return key;
  return null;
}

function mergeChip(g, fromId, intoId) {
  const d = S.cert.data;
  const from = d.chips[fromId], into = d.chips[intoId];
  if (!from || !into) return;
  for (const imgId of from.images) {
    if (!into.images.includes(imgId)) into.images.push(imgId);
    d.placed[imgId] = into.id;
  }
  removeChip(g, fromId);
}

// Recheck saved placements too: old drafts may combine two photos with the same number but different models.
function checkPlacements(g) {
  const proof = S.seq?.[g.id]?.proof;
  if (!proof) return false;
  const d = S.cert.data;
  let changed = false;
  for (const id of groupChipIds(g)) {
    const chip = d.chips[id];
    if (!chip || chip.src !== 'ai' || chip.userConfirmed) continue;
    const row = chipRow(g, id);
    const images = chip.images || [];
    const sources = images.map(k => proof[k]).filter(Boolean);
    if (!sources.length) continue;
    const matching = sources.filter(p => !row || chip.userMoved || !p.rows.length || p.rows.includes(row));
    for (const key of ['ref', 'lot']) {
      if (!chip[key] || (chip.ai0?.[key] && chip.ai0[key] !== chip[key])) continue;
      if (!matching.some(p => normSn(p[key]) === normSn(chip[key]))) {
        chip[key] = '';
        changed = true;
      }
    }
    if (!chip.sn || (chip.ai0?.sn && chip.ai0.sn !== chip.sn)) continue;
    const supports = p => p.sn.some(s => normSn(s) === normSn(chip.sn));
    if (matching.some(supports)) continue;
    if (sources.length < images.length) continue;
    if (!sources.some(supports)) {
      // Leave each image available for inspection. An unmarked number is not an editable default.
      removeChip(g, id, true);
      for (const imgId of images) {
        if (d.placed[imgId] !== id) continue;
        d.placed[imgId] = groupChipIds(g).find(k => d.chips[k]?.images.includes(imgId)) || 'skip';
      }
      changed = true;
    } else if (row) {
      // An unrelated shot used to be appended only because its predicted SN was similar.
      chip.images = images.filter(imgId => {
        if (supports(proof[imgId])) return true;
        if (d.placed[imgId] === id) d.placed[imgId] = groupChipIds(g).find(k => k !== id && d.chips[k]?.images?.includes(imgId)) || 'skip';
        return false;
      });
      for (const col of g.cells[row]) {
        const pos = col.indexOf(id);
        if (pos >= 0) col.splice(pos, 1);
      }
      chip.wrongModel = expectedModel(g, row) || kindName(g, row);
      g.tray.push(id);
      changed = true;
    }
  }
  return changed;
}

function sameLabelBranch(a, b) {
  return ['ref', 'lot', 'model', 'year'].every(k => normSn(a[k]) === normSn(b[k]));
}

function syncChips() {
  const d = S.cert.data;
  let changed = false;
  d.placedAt ||= {};
  d.userSkip ||= {};
  const supported = new Set();
  for (const img of S.images) {
    const p = proofOf(img);
    for (const sn of p?.sn || []) supported.add(JSON.stringify([img.group_id, kindOf(img), normSn(sn)]));
  }
  for (const img of S.images) {
    if (img.status !== 'done') continue;
    const verified = proofOf(img);
    if ((notLabel(img) || verified?.excluded) && !d.userSkip[img.id]) {
      const placed = d.placed[img.id];
      if (placed !== 'skip' && (!placed || !touched(d.chips[placed]))) {
        if (placed) forgetImage(img.id, true);
        d.placed[img.id] = 'skip';
        d.placedAt[img.id] = placeSig(img);
        changed = true;
      }
      continue;
    }
    if (d.placed[img.id]) {
      const was = String(d.placedAt[img.id] ?? 0);
      if (was === placeSig(img)) continue;
      const [attempt, oldKind, oldFuse = ''] = was.includes('|') ? was.split('|') : [was, null];
      const chip = d.chips[d.placed[img.id]];
      const refused = oldFuse !== fuseSig(img) && chip && !touched(chip) && normSn(chip.sn) === normSn(chip.ai0?.sn);
      if (Number(attempt) === (img.attempt || 0) && !refused) {
        const kind = seqOf(img)?.kind ? kindOf(img) : '';
        const same = oldKind === null ? !kind || kind === img.ai?.kind : kind === oldKind;
        const g0 = d.groups.find((x) => x.id === img.group_id);
        if (!same && kind && g0?.item && !touched(chip) && chipRow(g0, chip.id) !== kind) reseat(g0, chip, kind, seqOf(img));
        d.placedAt[img.id] = placeSig(img);
        changed = true;
        continue;
      }
      forgetImage(img.id, refused && Number(attempt) === (img.attempt || 0));
      delete d.userSkip[img.id];
      changed = true;
    }
    const g = d.groups.find((x) => x.id === img.group_id);
    if (!g || !g.item) continue;
    ensureCells(g);
    const ai = { ...(img.ai || {}), kind: kindOf(img) };
    const proof = proofOf(img);
    if (proof) {
      ai.ref = proof.ref;
      ai.lot = proof.lot;
      ai.sn = proof.sn[0] || '';
      if (proof.rows.length && !proof.rows.includes(ai.kind)) ai.kind = 'other';
    }
    d.placedAt[img.id] = placeSig(img);
    if (ai.kind === 'none' || !ai.sn) {
      d.placed[img.id] = 'skip';
      changed = true;
      continue;
    }
    const rowKeys = labeledRows(g).map((r) => r.key);
    const fu = fuseOf(img);
    const sns = proof ? proof.sn.map((sn, i) => {
      const fused = fu?.sn?.[i];
      return fused && supported.has(JSON.stringify([g.id, ai.kind, normSn(fused)])) ? fused : sn;
    }) : fu?.sn || (ai.sn_list?.length ? ai.sn_list : [ai.sn]);
    let firstChip = null;
    sns.forEach((sn, i) => {
      const unit = i === 0 ? img.unit : -1;
      const flag = fu?.flag?.[i] || '';
      const groupChips = groupChipIds(g).map((id) => d.chips[id]).filter(Boolean);
      const sameType = (c) => (chipRow(g, c.id) || c.kind) === ai.kind;
      const sameSerial = sn ? groupChips.filter(c => normSn(c.sn) === normSn(sn) && sameType(c)) : [];
      // Keep different branches even when they refer to one serialized unit.
      let chip = sameSerial.find(c => sameLabelBranch(c, ai) && !touched(c));
      if (chip) {
        if (!chip.images.includes(img.id)) chip.images.push(img.id);
        if (chip.src === 'ai' && !flag && (ai.confidence ?? 0) > (chip.conf ?? 0)) {
          chip.conf = ai.confidence;
          chip.images = [img.id, ...chip.images.filter((x) => x !== img.id)];
        }
        if (flag && chip.src === 'ai' && !touched(chip)) {
          chip.conf = Math.min(chip.conf ?? 0, 0.55);
          if (!(chip.check || '').includes(flag)) chip.check = [chip.check, flag].filter(Boolean).join('; ');
        }
        if (!touched(chip)) for (const f of ['model', 'year', 'maker', 'country', 'ref', 'lot']) {
          if (chip[f] || !ai[f]) continue;
          chip[f] = ai[f];
          if (chip.ai0 && f in chip.ai0) chip.ai0[f] = ai[f];
        }
      } else {
        const suspect = !sameSerial.length && groupChips.find((c) => c.sn && looseSn(c.sn) === looseSn(sn));
        chip = {
          id: uid('c'), sn: sn || '', model: ai.model || '', year: ai.year || '', maker: ai.maker || '', ref: ai.ref || '', lot: ai.lot || '',
          product: ai.product || '', match: ai.match || '', matchReason: ai.match_reason || '', check: [ai.check, fu?.note, flag].filter(Boolean).join('; '),
          country: ai.country || '', images: [img.id], conf: flag ? Math.min(ai.confidence ?? 0, 0.55) : ai.confidence ?? 0, src: 'ai', kind: ai.kind, modelChecked: true,
          ai0: { sn: sn || '', kind: ai.kind, model: ai.model || '', ref: ai.ref || '', lot: ai.lot || '', year: ai.year || '' },
          ...(suspect ? { dupOf: suspect.id } : {}),
          ...(seqOf(img)?.src === 'seq' ? { seq: seqOf(img).note } : {}),
        };
        d.chips[chip.id] = chip;
        const want = rowKeys.includes(ai.kind) ? wrongModel(g, chip, ai.kind) : '';
        if (want) chip.wrongModel = want;
        const existing = g.cells[ai.kind]?.findIndex(col => sameSerial.some(c => col.includes(c.id))) ?? -1;
        const col = !suspect && !want && rowKeys.includes(ai.kind) ? (existing >= 0 ? existing : pickColumn(g, ai.kind, unit)) : -1;
        if (col >= 0) g.cells[ai.kind][col].push(chip.id);
        else g.tray.push(chip.id);
      }
      firstChip ||= chip;
    });
    d.placed[img.id] = firstChip.id;
    changed = true;
  }
  for (const g of d.groups) {
    for (const id of groupChipIds(g)) {
      const chip = d.chips[id];
      if (!chip || chip.sn || chip.userConfirmed || chip.src !== 'ai' || chip.images.some((x) => S.images.find((i) => i.id === x)?.ai?.sn)) continue;
      for (const x of chip.images) d.placed[x] = 'skip';
      removeChip(g, id);
      changed = true;
    }
  }
  for (const img of S.images) {
    if (d.placed[img.id] !== 'skip' || d.userSkip[img.id] || img.ai?.sn || notLabel(img)) continue;
    const evidence = proofOf(img) || img.ai;
    if (evidence?.ref || evidence?.lot || img.ai?.year) continue;
    const sn = fuseOf(img)?.attach;
    const g = sn && d.groups.find((x) => x.id === img.group_id);
    const chip = g?.item && groupChipIds(g).map((id) => d.chips[id]).find((c) => c?.sn && normSn(c.sn) === normSn(sn) && chipRow(g, c.id) === kindOf(img));
    if (!chip) continue;
    chip.images.push(img.id);
    d.placed[img.id] = chip.id;
    changed = true;
  }
  for (const g of d.groups) {
    if (!g.item) continue;
    for (const [key, cols] of Object.entries(g.cells || {})) for (const col of cols) {
      for (const id of [...col]) {
        const chip = d.chips[id];
        if (!chip || chip.src !== 'ai' || chip.modelChecked) continue;
        chip.modelChecked = true;
        changed = true;
        const want = wrongModel(g, chip, key);
        if (!want) continue;
        chip.wrongModel = want;
        col.splice(col.indexOf(id), 1);
        g.tray.push(id);
      }
    }
  }
  for (const g of d.groups) {
    if (g.item && checkPlacements(g)) changed = true;
    const facts = S.seq?.[g.id]?.facts;
    if (!facts || !g.item) continue;
    const proof = S.seq[g.id].proof;
    const next = JSON.stringify(Object.fromEntries(Object.entries(facts).map(([row, list]) => [row, list.filter(f => {
      const p = proof?.[f.image];
      const edit = d.chips[d.placed[f.image]];
      return !edit?.userConfirmed && !d.userSkip[f.image] && (!p?.rows.length || p.rows.includes(row));
    })])));
    if (JSON.stringify(g.facts || {}) !== next) { g.facts = JSON.parse(next); changed = true; }
  }
  if (changed) save();
  return changed;
}

// The shooting-order pass moved an image to another row: move its (untouched AI) chip, keeping its id and history.
function reseat(g, chip, kind, seq) {
  ensureCells(g);
  for (const cols of Object.values(g.cells)) for (const col of cols) { const i = col.indexOf(chip.id); if (i >= 0) col.splice(i, 1); }
  g.tray = g.tray.filter((id) => id !== chip.id);
  chip.kind = kind;
  if (seq?.src === 'seq') chip.seq = seq.note; else delete chip.seq;
  const known = labeledRows(g).some((r) => r.key === kind);
  const want = known ? wrongModel(g, chip, kind) : '';
  const col = known && !want && !chip.dupOf ? pickColumn(g, kind, -1) : -1;
  if (col >= 0) g.cells[kind][col].push(chip.id);
  else g.tray.push(chip.id);
}

function kindLabel(chip) {
  const g = S.cert.data.groups.find((x) => groupChipIds(x).includes(chip.id));
  return g && chip.kind && chip.kind !== 'other' ? kindName(g, chip.kind) : '';
}

function removeChip(g, chipId, quiet = false) {
  for (const cols of Object.values(g.cells)) for (const col of cols) {
    const i = col.indexOf(chipId);
    if (i >= 0) col.splice(i, 1);
  }
  g.tray = g.tray.filter((id) => id !== chipId);
  const chip = S.cert.data.chips[chipId];
  if (chip?.ai0 && !quiet) (S.cert.data.ai_removed ||= []).push({ ...chip.ai0, group: g.id, at: Date.now() });
  delete S.cert.data.chips[chipId];
}

// quiet: the image moves to its fused label's chip; an emptied AI chip is not a reviewer's deletion
function forgetImage(imageId, quiet = false) {
  const d = S.cert.data;
  delete d.placed[imageId];
  if (d.placedAt) delete d.placedAt[imageId];
  for (const g of d.groups) {
    for (const id of groupChipIds(g)) {
      const chip = d.chips[id];
      if (!chip) continue;
      chip.images = chip.images.filter((x) => x !== imageId);
      if (!chip.images.length && chip.src === 'ai') removeChip(g, id, quiet);
    }
  }
}

function resetGroupChips(g) {
  for (const id of groupChipIds(g)) delete S.cert.data.chips[id];
  g.cells = {};
  g.tray = [];
  for (const img of S.images.filter((i) => i.group_id === g.id)) delete S.cert.data.placed[img.id];
  ensureCells(g);
}

const TEM_FIELDS = ['model', 'sn', 'year', 'maker', 'country'];
const accName = (a) => (a.ten || '').replace(/^\s*[-–+]\s*/, '');

function temSuggestions(g) {
  return (g.item?.phu_kien || []).filter((a) => !a.co_tem && !a.temNo && !MAIN_BODY_RE.test(accName(a)))
    .map((acc) => ({ acc, imgs: S.images.filter((i) => i.group_id === g.id && i.status === 'done' && kindOf(i) === acc.key) }))
    .filter((s) => s.imgs.length);
}

function answerTem(g, key, yes) {
  const d = S.cert.data;
  const acc = g.item.phu_kien.find((a) => a.key === key);
  if (!acc) return;
  const snap = snapshotCert();
  const waiting = g.tray.filter((id) => d.chips[id]?.kind === key);
  if (yes) {
    acc.co_tem = true;
    acc.tem_src = 'user';
    acc.truong ||= [...TEM_FIELDS];
    ensureCells(g);
    for (const id of waiting) {
      const col = d.chips[id]?.wrongModel ? -1 : pickColumn(g, key, -1);
      if (col < 0) continue;
      g.tray = g.tray.filter((x) => x !== id);
      g.cells[key][col].push(id);
    }
  } else {
    acc.temNo = true;
    for (const id of waiting) quickDeleteChip(g, id, true);
  }
  save();
  renderReview();
  undoable(yes ? `Đã bật ghi tem cho “${accName(acc)}”` : `Không ghi tem cho “${accName(acc)}”`, snap);
}

const candNum = (img) => S.cert.data.userSkip?.[img.id] && img.ai?.photo === 'tem'
  ? proofOf(img)?.sn?.[0] || '' : '';

// An unnumbered photo is evidence to inspect, not a serial or a group of identical labels.
function rowCandidates(g, key) {
  const d = S.cert.data;
  const want = normSn(expectedModel(g, key));
  return S.images.filter((img) => {
    if (img.group_id !== g.id || img.status !== 'done' || d.placed[img.id] !== 'skip' || d.userSkip?.[img.id]) return false;
    if (notLabel(img)) return false;
    const kind = kindOf(img);
    if (kind && kind !== 'other' && kind !== 'none') return kind === key;
    return want.length >= 4 && [img.ai?.model, img.ai?.ref].some(code => normSn(code) === want);
  });
}

async function retryImages(imgs, limit = 6) {
  const out = { sent: 0, skipped: 0, failed: 0 };
  await mapLimit(imgs, limit, async (img) => {
    try {
      const res = await api(`/api/images/${img.id}/retry`, { method: 'POST' });
      if (res.skipped) { out.skipped++; return; }
      delete res.skipped;
      Object.assign(img, res);
      out.sent++;
    } catch (_) {
      out.failed++;
    }
  });
  return out;
}

const retrySummary = (r) => [r.sent ? `Đã gửi ${r.sent} ảnh cho AI đọc lại` : '', r.skipped ? `${r.skipped} ảnh giữ kết quả cũ (server không còn ảnh lớn)` : '', r.failed ? `${r.failed} ảnh gửi lỗi` : ''].filter(Boolean).join(' · ');

// ---------------- step 2: groups & uploads ----------------

const uploadBar = $('#upload-bar');

function renderGroups() {
  const d = S.cert.data;
  $('#step').innerHTML = `
    ${poolCard() || '<div id="photo-progress"></div>'}
    <div id="groups"></div>
    <button type="button" class="ghost" id="add-group">${icon('plus')} Thêm thiết bị (model máy chính khác)</button>
    <div class="actionbar">
      <a class="btn ghost back" href="#/cert/${S.cert.id}/1">${icon('left')}<span class="back-lbl"> Thông tin chung</span></a>
      <a class="btn" href="#/cert/${S.cert.id}/3">Duyệt chứng thư ${icon('right')}</a>
    </div>`;
  $('#photo-progress').append(uploadBar);
  $('#groups').innerHTML = d.groups.map((g, i) => groupCard(g, i)).join('') || '<div class="card muted">Thêm thiết bị hoặc nhập yêu cầu ở bước 1 trước khi tải ảnh.</div>';
  $('#add-group').addEventListener('click', () => {
    const g = { id: uid('g'), model_key: '', item: null, units: 1, overrides: {}, cells: {}, tray: [] };
    d.groups.push(g);
    save();
    renderGroups();
  });
  d.groups.forEach(bindGroup);
  bindPool();
}

function configTable(g) {
  const item = g.item;
  const unitName = item.don_vi || 'máy';
  const withTem = item.phu_kien.filter((a) => a.co_tem).length;
  const open = S.configOpen?.[g.id];
  return `
    <details class="config" data-config ${open ? 'open' : ''}>
      <summary><b>${item.phu_kien.length} thiết bị đi kèm, ${withTem} có tem</b> <span class="muted">· ${esc([item.model, item.hang_sx, item.nuoc_sx].filter(Boolean).join(' · '))}</span> <span class="link">Sửa</span></summary>
      <p class="small muted">Số lượng mỗi mục × ${g.units} ${esc(unitName)}.</p>
      ${item.phu_kien.length ? pickBar({ all: false }) : ''}
      <div class="table-scroll"><table class="list small">
        <thead><tr><th scope="col" class="pick-col">${pickAll('Chọn tất cả thiết bị đi kèm')}</th><th scope="col">Thiết bị</th><th scope="col">Model / Hãng / Nước (theo yêu cầu)</th><th scope="col" style="width:110px">SL / 1 ${esc(unitName)}</th><th scope="col">Tổng</th><th scope="col"><label class="th-check"><input type="checkbox" data-tem-all aria-label="Có tem: tất cả thiết bị đi kèm"> Có tem</label></th><th scope="col"><span class="sr-only">Xoá</span></th></tr></thead>
        <tbody>
          <tr><td></td><td><b>Máy chính</b></td><td>${esc([item.model, item.hang_sx, item.nuoc_sx, codesText(item)].filter(Boolean).join(' / '))}${snNote(item, g)}</td><td>1</td><td><b>${pad2(g.units)} ${esc(unitName)}</b></td><td>${icon('check')}<span class="sr-only">Có tem</span></td><td></td></tr>
          ${item.phu_kien.map((a, idx) => `
            <tr>
              <td class="pick-col">${pickBox(`acc:${g.id}`, a.key, `Chọn ${accName(a) || 'mục phụ'}`)}</td>
              <td>${esc(a.ten)}${a.ghi_chu ? ` <span class="muted">(${esc(a.ghi_chu)})</span>` : ''}${a.cong_thuc ? `<div class="muted">${esc(a.cong_thuc)}</div>` : ''}</td>
              <td class="muted">${esc([a.model, a.hang, a.nuoc, codesText(a)].filter(Boolean).join(' / '))}${snNote(a, g)}</td>
              <td><input type="number" class="compact" min="0" step="any" value="${esc(a.sl_moi_may)}" data-sl="${idx}" aria-label="Số lượng ${esc(accName(a))} trên 1 ${esc(unitName)}"></td>
              <td data-total="${idx}">${accTotalHtml(g, a)}</td>
              <td><input type="checkbox" data-tem="${idx}" ${a.co_tem ? 'checked' : ''} aria-label="${esc(accName(a))} có tem">${aiTem(a)}</td>
              <td><button type="button" class="icon-btn" data-del-acc="${esc(a.key)}" title="Xoá dòng này khỏi chứng thư" aria-label="Xoá ${esc(accName(a))}">${icon('trash')}</button></td>
            </tr>`).join('')}
        </tbody>
      </table></div>
      <div class="row">
        <button type="button" class="ghost small" data-act="save-catalog">Lưu cấu hình này vào danh mục sản phẩm</button>
        <span class="muted small">Lần sau gặp model này sẽ dùng lại gợi ý nhận diện tem.</span>
      </div>
    </details>`;
}

function groupCard(g, i) {
  const catalogItem = S.catalog.find((c) => c.key === g.model_key);
  const stale = !g.source && g.item && catalogItem && JSON.stringify(catalogItem) !== JSON.stringify(g.item);
  return `
    <section class="card" data-group="${g.id}">
      <div class="card-head">
        <div>
          <h2>Thiết bị ${pad2(i + 1)}${g.item ? ` · ${esc(g.item.ten_hang)}` : ''}</h2>
          ${g.source ? `<div class="small muted">${icon('file')} ${esc(g.source.file)}${g.source.stt ? ` · STT ${esc(g.source.stt)}` : ''}</div>` : ''}
        </div>
        <div class="menu">
          <button type="button" class="icon-btn" data-menu aria-haspopup="true" aria-expanded="false" aria-label="Thao tác khác cho thiết bị ${pad2(i + 1)}">${icon('more')}</button>
          <div class="menu-pop" role="menu" hidden><button type="button" role="menuitem" class="danger-text" data-act="del-group">Xoá thiết bị này…</button></div>
        </div>
      </div>
      ${noticeList(g.source?.warnings)}
      ${!g.model_key && !g.item ? '<p class="muted small">Chưa chọn model. AI sẽ nhận diện từ ảnh tải lên.</p>' : ''}
      <div class="unit bulk" data-unit="-1">
        <div class="row spread photo-results">
          <span data-count aria-live="polite"></span>
          ${S.cert.data.groups.length > 1 ? `<button type="button" class="link-btn small" data-act="add-specific">${icon('plus')} Thêm ảnh riêng cho thiết bị ${pad2(i + 1)}</button>` : ''}
        </div>
        <div data-thumb-tools></div>
        <div class="thumbs" data-thumbs></div>
      </div>
      <div class="row config-row">
        <label class="field grow"><span>Model máy chính</span>
          <select data-act="model">
            <option value="">— Chọn model —</option>
            ${g.item && !catalogItem ? `<option value="${esc(g.model_key)}" selected>${esc(g.item.model || g.model_key)} · ${esc(g.item.ten_hang)} (từ file yêu cầu)</option>` : ''}
            ${S.catalog.map((c) => `<option value="${esc(c.key)}" ${c.key === g.model_key ? 'selected' : ''}>${esc(c.key)} · ${esc(c.ten_hang)}</option>`).join('')}
          </select>
        </label>
        <label class="field units-field"><span>Số máy</span>
          <input type="number" min="1" max="${MAX_UNITS}" value="${g.units}" data-act="units">
        </label>
      </div>
      ${stale ? `<div class="notice small">Danh mục sản phẩm đã thay đổi. <button type="button" class="small ghost" data-act="refresh-item">Cập nhật theo danh mục mới</button></div>` : ''}
      ${g.item ? configTable(g) : ''}
      ${splitMode(g) ? `
        <div class="row spread split-head">
          <h3>Ảnh đã chia theo từng máy</h3>
          <button type="button" class="ghost small" data-act="split-off">Ẩn chế độ chia theo máy</button>
        </div>
        <div data-act="folder">${dropZone('', `${icon('catalog')} Kéo thả thư mục có các thư mục con Máy 1, Máy 2…`, 'mỗi thư mục con = một máy · hoặc bấm để chọn', '', true, 'data-folder')}</div>
        <div class="units">
          ${Array.from({ length: g.units }, (_, u) => `
            <div class="unit" data-unit="${u}">
              <div class="row spread"><b>Máy ${u + 1}</b><span class="muted small" data-count></span></div>
              ${dropZone('', `Ảnh của riêng máy ${u + 1}`, 'kéo thả hoặc bấm để chọn', 'image/*,.heic,.heif', true, 'data-act="files"')}
              <div data-thumb-tools></div>
              <div class="thumbs" data-thumbs></div>
            </div>`).join('')}
        </div>`
        : g.units > 1 ? `<div class="split-head"><button type="button" class="link-btn small" data-act="split-on">Tải theo từng máy</button>
            <span class="muted small">Chỉ dùng khi đã tách thư mục Máy 1, Máy 2…</span></div>` : ''}
    </section>`;
}

const unitLabel = (unit) => (unit >= 0 ? `Máy ${unit + 1}` : 'Ảnh chung');

function splitMode(g) {
  return g.splitUnits || S.images.some((i) => i.group_id === g.id && i.unit >= 0) || S.pending.some((p) => p.groupId === g.id && p.unit >= 0);
}

async function deleteGroup(g) {
  const d = S.cert.data;
  const imgs = S.images.filter((i) => i.group_id === g.id && !i.pool);
  const name = g.item ? `${g.item.ten_hang || ''}${g.item.model ? ` (${g.item.model})` : ''}` : 'này';
  if (!await ask(`Xoá thiết bị ${name}?`, `<p>Dòng máy chính và toàn bộ thiết bị đi kèm sẽ bị xoá khỏi chứng thư${imgs.length ? `, cùng <b>${imgs.length} ảnh</b> đã tải lên` : ''}. Không hoàn tác được.</p>`, { ok: 'Xoá thiết bị', danger: true })) return false;
  dropQueued((p) => p.groupId === g.id);
  UP.origQueue = UP.origQueue.filter((j) => !imgs.some((i) => i.id === j.id));
  resetGroupChips(g);
  d.groups = d.groups.filter((x) => x.id !== g.id);
  S.images = S.images.filter((i) => i.group_id !== g.id || i.pool);
  await Promise.all([saveNow(), deleteImagesBulk(imgs)]);
  return true;
}

async function deleteImagesBulk(imgs) {
  if (!imgs.length) return;
  try {
    await api(`/api/certs/${S.cert.id}/images/delete`, { method: 'POST', json: { ids: imgs.map((i) => i.id) } });
  } catch (e) {
    toast(`Xoá ảnh trên server thất bại: ${e.message}`, true);
  }
}

async function withBusy(button, label, fn) {
  const content = [...button.childNodes];
  button.disabled = true;
  button.textContent = label;
  try {
    return await fn();
  } finally {
    if (button.isConnected) {
      button.disabled = false;
      button.replaceChildren(...content);
    }
  }
}

async function deleteAccessory(g, key) {
  const acc = g.item.phu_kien.find((a) => a.key === key);
  if (!acc) return false;
  const chips = (g.cells[key] || []).flat().filter((id) => S.cert.data.chips[id]);
  const label = accName(acc);
  if (!await ask(`Xoá dòng “${label}” khỏi chứng thư?`, chips.length ? `<p>${chips.length} tem của dòng này sẽ chuyển xuống “Tem chưa xếp”.</p>` : '', { ok: 'Xoá dòng', danger: true })) return false;
  g.item.phu_kien = g.item.phu_kien.filter((a) => a !== acc);
  delete g.overrides?.[key];
  ensureCells(g);
  save();
  return true;
}

function accTotalHtml(g, a) {
  return `<b>${esc(String(g.units * (Number(a.sl_moi_may) || 0)))} ${esc(a.don_vi)}</b> <span class="muted">= ${g.units} × ${esc(a.sl_moi_may)}</span>`;
}

function bindGroup(g) {
  const card = $(`[data-group="${g.id}"]`);
  if (!card) return;
  const d = S.cert.data;
  bindMenus(card);
  $('[data-config]', card)?.addEventListener('toggle', (e) => { (S.configOpen ||= {})[g.id] = e.target.open; });
  $('[data-act="del-group"]', card).addEventListener('click', async (e) => {
    if (await withBusy(e.currentTarget, 'Đang xoá…', () => deleteGroup(g))) renderGroups();
  });
  $$('[data-del-acc]', card).forEach((b) => b.addEventListener('click', async () => {
    if (await deleteAccessory(g, b.dataset.delAcc)) renderGroups();
  }));
  $$('[data-sl]', card).forEach((input) => input.addEventListener('change', () => {
    const acc = g.item.phu_kien[Number(input.dataset.sl)];
    acc.sl_moi_may = Number(input.value) || 0;
    save();
    const cell = $(`[data-total="${input.dataset.sl}"]`, card);
    if (cell) cell.innerHTML = accTotalHtml(g, acc);
  }));
  $$('[data-tem]', card).forEach((input) => input.addEventListener('change', () => {
    const acc = g.item.phu_kien[Number(input.dataset.tem)];
    acc.co_tem = input.checked;
    acc.tem_src = 'user';
    if (acc.co_tem) acc.truong ||= ['model', 'sn', 'year', 'maker', 'country'];
    ensureCells(g);
    save();
    renderGroups();
  }));
  pickConfig(g, card);
  $('[data-act="save-catalog"]', card)?.addEventListener('click', async () => {
    const entry = { ...clone(g.item), key: g.item.model || g.model_key };
    const exists = S.catalog.some((c) => c.key === entry.key);
    if (exists && !await ask(`Ghi đè model ${entry.key}?`, '<p>Model này đã có trong danh mục sản phẩm. Thay bằng cấu hình đang xem?</p>', { ok: 'Ghi đè' })) return;
    const next = exists ? S.catalog.map((c) => (c.key === entry.key ? entry : c)) : [...S.catalog, entry];
    S.catalog = await api('/api/catalog', { method: 'PUT', json: next });
    S.catEdit = null;
    g.model_key = entry.key;
    save();
    toast(`Đã lưu ${entry.key} vào danh mục sản phẩm`);
  });
  $('[data-act="model"]', card).addEventListener('change', async (e) => {
    const imgs = S.images.filter((i) => i.group_id === g.id);
    const warn = g.source
      ? '<p>Chọn model từ danh mục sản phẩm sẽ thay cấu hình lấy từ file yêu cầu.</p>'
      : '<p>AI sẽ đọc lại toàn bộ ảnh của thiết bị này và xếp tem lại từ đầu.</p>';
    const value = e.target.value;
    if ((imgs.length || g.source) && !await ask('Đổi model máy chính?', warn, { ok: 'Đổi model' })) {
      e.target.value = g.model_key;
      return;
    }
    delete g.source;
    g.model_key = value;
    g.item = g.model_key ? clone(S.catalog.find((c) => c.key === g.model_key)) : null;
    g.overrides = {};
    resetGroupChips(g);
    await saveNow();
    if (imgs.length) {
      toast(retrySummary(await retryImages(imgs)));
      startPolling();
    }
    renderGroups();
  });
  $('[data-act="refresh-item"]', card)?.addEventListener('click', async () => {
    g.item = clone(S.catalog.find((c) => c.key === g.model_key));
    ensureCells(g);
    await saveNow();
    renderGroups();
  });
  $('[data-act="units"]', card).addEventListener('change', (e) => {
    const n = Math.max(1, Math.min(MAX_UNITS, Math.trunc(Number(e.target.value)) || 1));
    const used = Math.max(0, ...S.images.filter((i) => i.group_id === g.id).map((i) => i.unit + 1), ...S.pending.filter((p) => p.groupId === g.id).map((p) => p.unit + 1));
    if (n < used) {
      toast(`Máy ${used} đang có ảnh, xoá ảnh trước khi giảm số máy.`, true);
      e.target.value = g.units;
      return;
    }
    g.units = n;
    ensureCells(g);
    save();
    renderGroups();
  });

  $('[data-act="add-specific"]', card)?.addEventListener('click', () => {
    const body = dialog(`<h2>Thêm ảnh riêng</h2>
      <p class="photo-destination">${esc(groupTitle(g.id))}</p>
      ${dropZone('', `${icon('catalog')} Chọn thư mục ảnh`, 'Hoặc kéo thả ảnh vào đây', 'image/*,.heic,.heif', true, '', true)}
      <div class="row dlg-actions"><button type="button" class="ghost" data-close>Huỷ</button></div>`, 'narrow');
    bindPhotoPicker($('.drop', body), g);
  });
  const folder = $('[data-act="folder"] .drop', card);
  if (folder) {
    $('input', folder).setAttribute('webkitdirectory', '');
    bindPhotoPicker(folder, g, 'folders');
  }
  $('[data-act="split-on"]', card)?.addEventListener('click', () => { g.splitUnits = true; save(); renderGroups(); });
  $('[data-act="split-off"]', card)?.addEventListener('click', () => {
    if (S.images.some((i) => i.group_id === g.id && i.unit >= 0)) return toast('Đã có ảnh chia theo máy, xoá các ảnh đó trước khi ẩn.', true);
    g.splitUnits = false;
    save();
    renderGroups();
  });

  $$('.unit', card).forEach((el) => {
    const unit = Number(el.dataset.unit);
    if (unit >= 0) bindPhotoPicker($('[data-act="files"]', el), g, unit);
    paintUnit(g.id, unit);
  });
}

function bindDrop(zone, onDrop, onPick) {
  const input = $('input', zone);
  const extra = zone.nextElementSibling?.classList.contains('drop-extra') ? zone.nextElementSibling : null;
  const dir = extra && $('input[data-dir]', extra);
  zone.addEventListener('click', (e) => { if (e.target !== input) input.click(); });
  $('[data-pick-folder]', extra || document.createElement('i'))?.addEventListener('click', () => dir.click());
  dir?.addEventListener('change', () => {
    const files = [...dir.files].filter(isImage);
    dir.value = '';
    if (!files.length) return toast('Thư mục này không có ảnh.', true);
    onPick({ files });
  });
  zone.addEventListener('keydown', (e) => {
    if (e.target === zone && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); input.click(); }
  });
  input.addEventListener('change', () => { onPick(input); input.value = ''; });
  zone.addEventListener('dragover', (e) => { e.preventDefault(); zone.classList.add('over'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('over'));
  zone.addEventListener('drop', (e) => {
    e.preventDefault();
    zone.classList.remove('over');
    onDrop(e.dataTransfer);
  });
}

async function readPhotoDrop(dt, receive) {
  const certId = S.cert?.id;
  const errors = [];
  let items;
  try {
    items = await filesFromDataTransfer(dt, errors);
  } catch {
    return toast('Không mở được thư mục. Hãy bấm chọn thư mục thay vì kéo thả.', true);
  }
  if (!certId || S.cert?.id !== certId) return;
  if (errors.length) {
    toast(`Không đọc được ${errors.length} mục: ${errors.slice(0, 3).join(', ')}. Kiểm tra quyền đọc rồi chọn lại.`, true);
    if (!items.some(x => isImage(x.file))) return;
  }
  return receive(items);
}

async function filesFromDataTransfer(dt, errors) {
  const entries = [...(dt.items || [])].map((i) => i.webkitGetAsEntry?.()).filter(Boolean);
  if (!entries.length) return [...dt.files].map((f) => ({ path: f.webkitRelativePath || f.name, file: f }));
  const out = [];
  const walk = async (entry, path) => {
    try {
      if (entry.isFile) {
        const file = await new Promise((res, rej) => entry.file(res, rej));
        out.push({ path: path + file.name, file });
      } else if (entry.isDirectory) {
        const reader = entry.createReader();
        let batch;
        do {
          batch = await new Promise((res, rej) => reader.readEntries(res, rej));
          for (const child of batch) await walk(child, `${path}${entry.name}/`);
        } while (batch.length);
      }
    } catch {
      errors.push(path + entry.name);
    }
  };
  for (const entry of entries) await walk(entry, '');
  return out;
}

function handleFolder(g, items) {
  noteRejects(g.id, items.map((x) => x.file).filter((f) => !isImage(f) && !/^\./.test(f.name)), 'Không phải file ảnh');
  items = items.filter((x) => isImage(x.file));
  if (!items.length) return toast('Không tìm thấy ảnh trong thư mục', true);
  const byDir = new Map();
  for (const it of items) {
    const seg = it.path.split('/').filter(Boolean);
    const dir = seg.length >= 3 ? seg[1] : seg.length === 2 ? seg[0] : '';
    if (!byDir.has(dir)) byDir.set(dir, []);
    byDir.get(dir).push(it.file);
  }
  const dirs = [...byDir.keys()].sort(naturalSort);
  if (dirs.length > g.units) {
    g.units = Math.min(MAX_UNITS, dirs.length);
    ensureCells(g);
    save();
    renderGroups();
  }
  dirs.forEach((dir, i) => addFiles(g, Math.min(i, g.units - 1), byDir.get(dir)));
  toast(`Đã nhận ${items.length} ảnh từ ${dirs.length} thư mục`);
}

// ---------------- cert-level photo pool (server app/pool.py) ----------------
// One drop for the whole certificate: the server puts each photo in the device its printed codes, request-sheet photos,
// subfolder or shooting order point at, and keeps every doubtful one in the "Unassigned equipment" tray for the user.
const POOL_ID = '_pool';
const POOL_DRAG = 'application/x-gskt-pool';
const poolImgs = () => S.images.filter((i) => i.pool).sort(byShot);
const trayImgs = () => poolImgs().filter((i) => !i.group_id && !i.pool.skip && i.status !== 'pending' && i.status !== 'analyzing');
const poolSig = (i) => (i.pool ? `${i.group_id}|${i.pool.src}|${i.pool.via}|${i.pool.low ? 1 : 0}|${i.pool.skip ? 1 : 0}|${i.pool.sugg.map((s) => s.group).join()}` : '');
const groupNo = (gid) => { const n = S.cert.data.groups.findIndex((g) => g.id === gid); return n < 0 ? '' : `Thiết bị ${pad2(n + 1)}`; };
const groupTitle = (gid) => { const g = S.cert.data.groups.find((x) => x.id === gid); return g ? `${groupNo(gid)}${g.item?.ten_hang ? ` · ${g.item.ten_hang}` : ''}` : ''; };
const NOT_LABEL = ['thiet_bi', 'giay_to', 'bao_bi', 'van_chuyen', 'khac'];
const notLabel = (i) => i.status === 'done' && (NOT_LABEL.includes(i.ai?.photo) || !!proofOf(i)?.excluded);

function poolCard() {
  const groups = S.cert.data.groups;
  if (!groups.length) return '';
  const single = groups.length === 1;
  const title = single ? `Tải ảnh cho ${groupTitle(groups[0].id)}` : 'Tải ảnh cho chứng thư';
  const hint = single
    ? `Tải chung ảnh máy chính và phụ kiện${groups[0].units > 1 ? ` của cả ${groups[0].units} máy` : ''}. AI sẽ xếp tem để bạn kiểm tra.`
    : `AI tự phân loại ảnh cho ${groups.length} thiết bị. Nếu ảnh chỉ thuộc một thiết bị, bạn có thể chọn thiết bị đó trước khi tải.`;
  return `
    <section class="card pool" data-pool aria-labelledby="pool-title">
      <h2 id="pool-title">${esc(title)}</h2>
      <p class="small muted">${esc(hint)}</p>
      <div class="unit bulk" data-unit="-1">
        ${dropZone('', `${icon('catalog')} Chọn thư mục ảnh`, 'Hoặc kéo thả thư mục hay ảnh vào đây', 'image/*,.heic,.heif', true, 'data-act="pool-files"', true)}
        <div id="photo-progress"></div>
        <div class="small muted" data-count aria-live="polite"></div>
        <div class="thumbs" data-pool-pending></div>
        <div data-pool-rejects></div>
      </div>
      <div data-tray></div>
    </section>`;
}

// Keep files local until the user confirms the destination. Preserve relative paths for automatic placement.
function bindPhotoPicker(zone, group = null, unit = -1) {
  const cert = S.cert;
  const picker = zone.closest('dialog');
  const receive = (items) => {
    if (S.cert !== cert || S.step !== 2 || (picker && (!picker.open || !zone.isConnected))) return;
    if (!picker && $('#dialog').open) return toast('Hãy xác nhận hoặc huỷ lần chọn ảnh trước.', true);
    const photos = items.filter(x => isImage(x.file));
    const count = photos.length;
    if (!count) return toast('Không tìm thấy ảnh. Hãy chọn ảnh hoặc thư mục khác.', true);
    const groups = [...cert.data.groups];
    const changed = () => toast('Danh sách thiết bị đã thay đổi. Vui lòng chọn lại ảnh.', true);
    if (!groups.length || (group && !groups.includes(group))) return changed();
    const fixed = unit !== -1;
    const choose = !fixed && groups.length > 1;
    const dest = group || groups[0];
    const first = photos[0];
    const root = first.path.split('/')[0];
    const folder = photos.every(x => x.path.startsWith(`${root}/`)) ? root : '';
    const suffix = unit === 'folders' ? ' · Chia theo thư mục con' : unit >= 0 ? ` · Máy ${unit + 1}` : '';
    const body = dialog(`<h2>Kiểm tra trước khi tải ${count} ảnh</h2>
      <div class="small muted file-name">${folder ? `${icon('catalog')} ${esc(folder)}` : `${icon('image')} ${esc(first.file.name)}${count > 1 ? ` và ${count - 1} ảnh khác` : ''}`}</div>
      ${choose ? `<label class="field"><span>Xếp ảnh vào</span>
        <select data-photo-target>
          <option value="${POOL_ID}">Tự phân loại theo thiết bị (khuyên dùng)</option>
          ${groups.map(g => `<option value="${esc(g.id)}" ${g === group ? 'selected' : ''}>${esc(groupTitle(g.id))}</option>`).join('')}
        </select></label>` : ''}
      <p class="photo-destination" aria-live="polite"></p>
      <div class="row dlg-actions">
        <button type="button" class="ghost" data-close>Huỷ</button>
        <button type="button" data-confirm-photos>${icon('upload')} Tải ${count} ảnh</button>
      </div>`, 'narrow');
    const select = $('[data-photo-target]', body);
    const describe = () => {
      $('.photo-destination', body).textContent = select?.value === POOL_ID
        ? `AI sẽ chia ảnh cho ${groups.length} thiết bị. Ảnh chưa rõ sẽ chờ bạn chọn.`
        : `${choose ? 'Chỉ tải cho ' : ''}${groupTitle(select?.value || dest.id)}${suffix}`;
    };
    describe();
    select?.addEventListener('change', describe);
    const confirm = $('[data-confirm-photos]', body);
    // Release the selected files even if the native dialog is dismissed with Escape.
    $('#dialog').addEventListener('close', () => {
      select?.removeEventListener('change', describe);
      confirm.remove();
    }, { once: true });
    confirm.addEventListener('click', () => {
      closeDialog();
      if (S.cert !== cert || S.step !== 2 || cert.data.groups.length !== groups.length || groups.some((g, i) => cert.data.groups[i] !== g)) return changed();
      if (unit === 'folders') return handleFolder(dest, items);
      if (!fixed && (!select || select.value === POOL_ID)) return addPoolFiles(items);
      const target = fixed ? dest : groups.find(g => g.id === select.value);
      if (!target || unit >= target.units) return changed();
      return addFiles(target, unit, items.map(x => x.file));
    }, { once: true });
  };
  bindDrop(zone, dt => readPhotoDrop(dt, receive),
    input => receive([...input.files].map(file => ({ path: file.webkitRelativePath || file.name, file }))));
}

function addPoolFiles(items) {
  items = items.filter((x) => isImage(x.file)).sort((a, b) => naturalSort(a.path, b.path));
  const base = Date.now() * 1000;
  items.forEach((x, i) => Object.assign(x.file, { poolPath: x.path, poolSeq: base + i }));
  return addFiles({ id: POOL_ID }, -1, items.map((x) => x.file));
}

function bindPool() {
  const card = $('[data-pool]');
  if (card) {
    bindPhotoPicker($('[data-act="pool-files"]', card));
    paintPool();
  }
  $$('#groups [data-group]').forEach((target) => {
    const gid = target.dataset.group;
    target.addEventListener('dragover', (e) => {
      if (!e.dataTransfer.types.includes(POOL_DRAG)) return;
      e.preventDefault();
      target.classList.add('pool-over');
    }, true);
    target.addEventListener('dragleave', (e) => { if (!target.contains(e.relatedTarget)) target.classList.remove('pool-over'); });
    target.addEventListener('drop', (e) => {
      const id = e.dataTransfer.getData(POOL_DRAG);
      target.classList.remove('pool-over');
      if (!id) return;
      e.preventDefault();
      e.stopPropagation();
      assignPool([id], gid);
    }, true);
  });
}

async function assignPool(ids, group) {
  try {
    await api(`/api/certs/${S.cert.id}/pool/assign`, { method: 'POST', json: { ids, group_id: group } });
  } catch (e) {
    return toast(`Không xếp được ảnh: ${e.message}`, true);
  }
  ids.forEach((id) => forgetImage(id, true));
  save();
  await fetchImages().catch(() => {});
  paintPool();
  S.cert.data.groups.forEach((g) => paintUnit(g.id, -1));
  renderSide();
  const n = ids.length > 1 ? `${ids.length} ảnh` : 'ảnh';
  toast(group === null ? `Đã trả ${n} về cho AI tự xếp` : group === '-' ? `Đã bỏ qua ${n} (không thuộc thiết bị nào)` : `Đã xếp ${n} vào ${groupNo(group)}`);
}

const poolNote = (img) => (!img.pool ? '' : img.pool.src === 'user' ? 'Bạn đã xếp ảnh này'
  : img.group_id ? `AI tự xếp từ ảnh chung của chứng thư: ${img.pool.via}${img.pool.low ? ' (chỉ dựa vào thứ tự chụp – nên kiểm tra)' : ''}` : '');

function poolMark(img) {
  if (!img.pool || !img.group_id || img.pool.src === 'only' || img.pool.src === 'user') return '';
  const low = img.pool.low && img.pool.src !== 'user';
  return `<span class="pool-mark${low ? ' low' : ''}" title="${esc(poolNote(img))}" aria-hidden="true">${low ? 'AI xếp?' : 'AI xếp'}</span>`;
}

function trayItem(img) {
  const [cls, label, long] = imageBadge(null, img);
  const sugg = img.pool.sugg.filter((s) => groupNo(s.group));
  const name = img.filename || 'Ảnh';
  return `<li class="pool-tray-item" draggable="true" data-pool-img="${img.id}">
      <div class="thumb"><button type="button" class="thumb-open" data-img="${img.id}" title="${esc(`${name}\n${long}`)}" aria-label="${esc(`${name}: ${long}`)}">
        <img loading="lazy" alt="" draggable="false" src="/files/${img.id}/thumb">${thumbBadge(cls, label)}</button></div>
      <div class="pool-tray-meta">
        <div class="small pool-tray-name" title="${esc(img.pool.path || name)}">${esc(name)}</div>
        ${sugg.length ? sugg.map((s, k) => `<button type="button" class="small ${k ? 'ghost' : ''}" data-accept="${img.id}" data-to="${esc(s.group)}" title="${esc(s.why)}">${icon('right')} ${esc(groupNo(s.group))}</button>`).join('') : '<span class="muted small">AI chưa có gợi ý</span>'}
        <select class="compact" data-move="${img.id}" aria-label="Xếp ${esc(name)} vào thiết bị">
          <option value="">Xếp vào…</option>
          ${S.cert.data.groups.map((g) => `<option value="${esc(g.id)}">${esc(groupTitle(g.id))}</option>`).join('')}
          <option value="-">Không thuộc thiết bị nào</option>
        </select>
      </div>
    </li>`;
}

function paintPool() {
  const el = $('[data-pool]');
  if (!el || !S.cert) return;
  const all = poolImgs();
  const tray = trayImgs();
  const skipped = all.filter((i) => i.pool.skip);
  const pend = S.pending.filter((p) => p.groupId === POOL_ID);
  const failedUp = pend.filter((p) => p.failed);
  const placed = S.images.filter(i => i.group_id).length;
  $('[data-count]', el).textContent = [
    S.images.length && `Đã nhận ${S.images.length} ảnh`, placed && `${placed} ảnh đã xếp vào thiết bị`,
    tray.length && `${tray.length} ảnh cần bạn chọn thiết bị`,
  ].filter(Boolean).join(' · ');
  $('[data-pool-pending]', el).innerHTML = [
    ...failedUp.map((p) => `<div class="thumb failed" data-tmp="${p.tmp}" title="${esc(p.file.name)}: ${esc(p.error || '')}">
        <div class="pending-name">${esc(p.file.name)}</div><div class="fail-msg">${icon('alert')} ${esc(p.error || 'Tải lỗi')}</div>
        <div class="fail-actions"><button type="button" class="small" data-up-retry="${p.tmp}">Thử lại</button>
        <button type="button" class="x" data-up-drop="${p.tmp}" aria-label="Bỏ ảnh ${esc(p.file.name)}">${icon('close')}</button></div></div>`),
    ...pend.filter((p) => p.active).map((p) => `<div class="thumb pending" data-tmp="${p.tmp}" title="${esc(p.file.name)}">
        <div class="pending-name">${esc(p.file.name)}</div><span class="badge">${esc(p.stage)}</span><div class="bar" style="width:${p.pct}%"></div></div>`),
  ].join('');
  const rejects = S.rejects[POOL_ID] || [];
  $('[data-pool-rejects]', el).innerHTML = rejects.length ? `<details class="plain"><summary class="small warning-text">${rejects.length} file không tải lên</summary>
    <ul class="small">${rejects.map((r) => `<li>${esc(r.name)}: ${esc(r.reason)}</li>`).join('')}</ul></details>` : '';
  const nonLabels = tray.filter(notLabel);
  const box = $('[data-tray]', el);
  box.innerHTML = tray.length || skipped.length ? `
    ${tray.length ? `<div class="pool-tray" role="region" aria-labelledby="tray-title">
      <div class="row spread"><h3 id="tray-title">Chưa xếp thiết bị <span class="badge warning">${tray.length}</span></h3>
        ${nonLabels.length ? `<button type="button" class="ghost small" data-skip-nonlabels title="Ảnh toàn cảnh, giấy tờ, bao bì, tem vận chuyển… không đưa vào chứng thư">Bỏ qua ${nonLabels.length} ảnh không phải tem thiết bị</button>` : ''}</div>
      <p class="small muted">Chọn thiết bị hoặc kéo ảnh vào đúng máy. Ảnh chưa xếp sẽ không được xuất.</p>
      <ul class="pool-tray-list">${tray.map(trayItem).join('')}</ul></div>` : ''}
    ${skipped.length ? `<details class="plain"><summary class="small">${skipped.length} ảnh đã bỏ qua (không thuộc thiết bị nào)</summary>
      <div class="row"><button type="button" class="ghost small" data-unskip>Trả lại cho AI tự xếp</button></div>
      <div class="thumbs mini">${skipped.map((i) => `<div class="thumb"><button type="button" class="thumb-open" data-img="${i.id}" aria-label="${esc(i.filename || 'Ảnh')}"><img loading="lazy" alt="" src="/files/${i.id}/thumb"></button></div>`).join('')}</div></details>` : ''}` : '';
  $$('[data-img]', el).forEach((t) => t.addEventListener('click', () => imageDialog(S.images.find((i) => i.id === t.dataset.img))));
  $$('[data-accept]', el).forEach((b) => b.addEventListener('click', () => assignPool([b.dataset.accept], b.dataset.to)));
  $$('[data-move]', el).forEach((s) => s.addEventListener('change', () => s.value && assignPool([s.dataset.move], s.value)));
  $$('[data-pool-img]', el).forEach((li) => li.addEventListener('dragstart', (e) => {
    e.dataTransfer.setData(POOL_DRAG, li.dataset.poolImg);
    e.dataTransfer.effectAllowed = 'move';
  }));
  $('[data-skip-nonlabels]', el)?.addEventListener('click', () => assignPool(nonLabels.map((i) => i.id), '-'));
  $('[data-unskip]', el)?.addEventListener('click', () => assignPool(skipped.map((i) => i.id), null));
  $$('[data-up-retry]', el).forEach((b) => b.addEventListener('click', () => retryUpload(S.pending.filter((p) => p.tmp === b.dataset.upRetry))));
  $$('[data-up-drop]', el).forEach((b) => b.addEventListener('click', () => dropFailed(S.pending.filter((p) => p.tmp === b.dataset.upDrop))));
}

function poolDialogRow(img) {
  if (!img.pool) return '';
  const current = img.pool.skip ? '-' : img.pool.src === 'user' ? img.group_id : '';
  return `<div class="pool-dlg row">
      <label class="field grow"><span>Thuộc thiết bị (ảnh chung của chứng thư)</span>
        <select data-pool-move>
          <option value="" ${current === '' ? 'selected' : ''}>AI tự xếp${img.group_id && img.pool.src !== 'user' ? ` (đang: ${esc(groupNo(img.group_id))})` : !img.group_id && !img.pool.skip ? ' (đang chưa xếp)' : ''}</option>
          ${S.cert.data.groups.map((g) => `<option value="${esc(g.id)}" ${current === g.id ? 'selected' : ''}>${esc(groupTitle(g.id))}</option>`).join('')}
          <option value="-" ${current === '-' ? 'selected' : ''}>Không thuộc thiết bị nào</option>
        </select></label>
      ${poolNote(img) ? `<div class="small seq-note">${esc(poolNote(img))}</div>` : ''}
    </div>`;
}

function bindPoolDialog(body, img) {
  $('[data-pool-move]', body)?.addEventListener('change', async (e) => {
    closeDialog();
    await assignPool([img.id], e.target.value === '' ? null : e.target.value);
  });
}

const isImage = (f) => !f.name.startsWith('._') && (/^image\//.test(f.type) || IMAGE_FILE.test(f.name));
const isHeic = (f) => /\.(heic|heif)$/i.test(f.name) || /hei[cf]/i.test(f.type);

function noteRejects(groupId, files, reason) {
  if (!files.length) return;
  (S.rejects[groupId] ||= []).push(...files.map((f) => ({ name: f.name || f, reason })));
}

const THUMB_LIMIT = 60;
const paintQueued = new Set();

function paintUnit(groupId, unit) {
  if (groupId && groupId !== POOL_ID && S.step === 2) paintUnit(POOL_ID, -1);
  const key = `${groupId}|${unit}`;
  if (paintQueued.has(key)) return;
  paintQueued.add(key);
  requestAnimationFrame(() => {
    paintQueued.delete(key);
    paintUnitNow(groupId, unit);
  });
}

function paintUnitNow(groupId, unit) {
  if (groupId === POOL_ID || !groupId) return paintPool();
  const el = $(`[data-group="${groupId}"] .unit[data-unit="${unit}"]`);
  if (!el || !S.cert) return;
  const refocus = keepFocus(el);
  const g = S.cert.data.groups.find((x) => x.id === groupId);
  const imgs = S.images.filter((i) => i.group_id === groupId && i.unit === unit).sort(byShot);
  const pend = S.pending.filter((p) => p.groupId === groupId && p.unit === unit && !p.failed);
  const active = pend.filter((p) => p.active);
  const reading = imgs.filter((i) => i.status === 'pending' || i.status === 'analyzing').length;
  const nFailed = S.pending.filter((p) => p.groupId === groupId && p.unit === unit && p.failed).length;
  $('[data-count]', el).textContent = `${imgs.length ? `${imgs.length} ảnh đã xếp` : 'Chưa có ảnh'}${pend.length ? ` · đang tải ${pend.length}` : ''}${nFailed ? ` · ${nFailed} ảnh tải lỗi` : ''}${reading ? ` · AI đang đọc ${reading}` : ''}`;
  const failedUp = S.pending.filter((p) => p.groupId === groupId && p.unit === unit && p.failed);
  const fkey = `${groupId}|${unit}`;
  const filter = S.thumbFilter[fkey] || 'all';
  const counts = { all: imgs.length };
  for (const img of imgs) { const k = imageBadge(g, img)[0]; counts[k] = (counts[k] || 0) + 1; }
  const tools = $('[data-thumb-tools]', el);
  if (tools) {
    tools.innerHTML = imgs.length ? `<div class="thumb-tools" role="group" aria-label="Lọc ảnh">
      ${THUMB_FILTERS.filter(([k]) => k === 'all' || counts[k]).map(([k, label]) => `<button type="button" class="chip-filter ${k === filter ? 'on' : ''}" aria-pressed="${k === filter}" data-tf="${k}">${label} <span>${counts[k] || 0}</span></button>`).join('')}
      </div>${pickBar()}` : '';
    $$('[data-tf]', tools).forEach((b) => b.addEventListener('click', () => { S.thumbFilter[fkey] = b.dataset.tf; paintUnitNow(groupId, unit); }));
  }
  const filtered = filter === 'all' ? imgs : imgs.filter((img) => imageBadge(g, img)[0] === filter);
  const showAll = S.showAll[fkey];
  const shown = showAll ? filtered : filtered.slice(0, THUMB_LIMIT);
  $('[data-thumbs]', el).innerHTML = [
    ...failedUp.map((p) => `<div class="thumb failed" data-tmp="${p.tmp}" title="${esc(p.file.name)}: ${esc(p.error || '')}">
        <div class="pending-name">${esc(p.file.name)}</div><div class="fail-msg">${icon('alert')} ${esc(p.error || 'Tải lỗi')}</div>
        <div class="fail-actions"><button type="button" class="small" data-up-retry="${p.tmp}">Thử lại</button>
        <button type="button" class="x" data-up-drop="${p.tmp}" aria-label="Bỏ ảnh ${esc(p.file.name)}">${icon('close')}</button></div></div>`),
    ...active.map((p) => `<div class="thumb pending" data-tmp="${p.tmp}" title="${esc(p.file.name)}">
        <div class="pending-name">${esc(p.file.name)}</div>
        <span class="badge">${esc(p.stage)}</span><div class="bar" style="width:${p.pct}%"></div></div>`),
    ...shown.map((img) => {
      const [cls, label, long] = imageBadge(g, img);
      return `<div class="thumb"><button type="button" class="thumb-open" data-img="${img.id}" title="${esc(`${img.filename || ''}\n${long}${poolNote(img) ? `\n${poolNote(img)}` : ''}`)}" aria-label="${esc(`${img.filename || 'Ảnh'}: ${long}`)}">
        <img loading="lazy" alt="" src="/files/${img.id}/thumb">
        ${thumbBadge(cls, label)}${poolMark(img)}</button>
        <button type="button" class="x" data-x="${img.id}" aria-label="Xoá ảnh ${esc(img.filename || '')}">${icon('close')}</button>
        <label class="thumb-pick">${pickBox(`img:${fkey}`, img.id, `Chọn ảnh ${img.filename || ''}`)}</label></div>`;
    }),
  ].join('') + (filtered.length > THUMB_LIMIT
    ? `<button type="button" class="ghost small" data-show-all>${showAll ? 'Thu gọn' : `Hiện tất cả ${filtered.length} ảnh (đang hiện ${THUMB_LIMIT} ảnh đầu theo giờ chụp)`}</button>` : '');
  $$('[data-img]', el).forEach((t) => {
    const open = () => imageDialog(S.images.find((i) => i.id === t.dataset.img));
    t.addEventListener('click', open);
  });
  $$('[data-x]', el).forEach((b) => b.addEventListener('click', () => deleteImage(b.dataset.x)));
  $$('[data-up-retry]', el).forEach((b) => b.addEventListener('click', () => retryUpload(S.pending.filter((p) => p.tmp === b.dataset.upRetry))));
  $$('[data-up-drop]', el).forEach((b) => b.addEventListener('click', () => dropFailed(S.pending.filter((p) => p.tmp === b.dataset.upDrop))));
  $('[data-show-all]', el)?.addEventListener('click', () => {
    S.showAll[fkey] = !showAll;
    paintUnitNow(groupId, unit);
  });
  bindPick(el, `img:${fkey}`, PICK_IMAGES);
  refocus();
}

const THUMB_FILTERS = [['all', 'Tất cả'], ['ok', 'Đã đọc tem'], ['warn', 'Cần xem'], ['none', 'Không phải tem'], ['wait', 'Đang đọc'], ['bad', 'Lỗi']];
const thumbIcon = { ok: 'check', warn: 'alert', none: 'minus', wait: 'clock', bad: 'close' };
const thumbBadge = (cls, label) => `<span class="badge ${cls}">${icon(thumbIcon[cls])}${esc(label)}</span>`;

// [filter class, short badge, full description]
function imageBadge(g, img) {
  if (img.status === 'pending' || img.status === 'analyzing') return ['wait', '', img.status === 'pending' ? 'Chờ AI đọc' : 'AI đang đọc'];
  if (img.status === 'error') return ['bad', 'Lỗi', `AI đọc lỗi: ${img.error || ''}`];
  const ai = img.ai || {};
  if (notLabel(img)) return ['none', '', photoLabel(img)];
  const proof = proofOf(img);
  const sn = proof?.sn?.[0] || '';
  const field = sn ? 'SN' : proof?.ref ? 'REF' : proof?.lot ? 'LOT' : ai.year ? 'Năm SX' : '';
  const long = `${kindName(g, kindOf(img))} · ${sn ? 'SN ' + sn : codesText(proof || {}) || ai.year || 'Cần kiểm tra tem'}`;
  if (!field || ai.confidence < 0.6 || kindOf(img) === 'other') return ['warn', '', long];
  return ['ok', field, long];
}

async function deleteImage(id) {
  if (!await ask('Xoá ảnh này?', '<p>Ảnh bị xoá khỏi server và khỏi bảng tem. Không hoàn tác được.</p>', { ok: 'Xoá ảnh', danger: true })) return;
  await api(`/api/images/${id}`, { method: 'DELETE' });
  UP.origQueue = UP.origQueue.filter((j) => j.id !== id);
  const img = S.images.find((i) => i.id === id);
  S.images = S.images.filter((i) => i.id !== id);
  forgetImage(id);
  save();
  if (img) paintUnit(img.group_id, img.unit);
  closeDialog();
  if (S.step === 3) renderReview();
}

function imageDialog(img) {
  if (!img) return;
  const g = S.cert.data.groups.find((x) => x.id === img.group_id);
  const ai = img.ai || {};
  const proof = proofOf(img);
  const sns = proof?.sn || [];
  const body = dialog(`
    <div class="row spread"><h2>${esc(img.filename || 'Ảnh')}</h2><span class="badge neutral">${esc(g ? unitLabel(img.unit) : '')}</span></div>
    ${needsReupload(img) ? `<div class="muted small file-info">${icon('file')} ${esc(imageInfo(img))} · <b>${img.status === 'error' ? 'AI đọc lỗi' : esc(photoLabel(img))}</b> – tìm file này trên máy nếu cần tải lại</div>` : ''}
    <div class="dlg-split">
      <img class="preview-img" src="/files/${img.id}/main" alt="Ảnh ${esc(img.filename || '')}">
      <div>
      ${img.status === 'done' ? `
        <dl class="kv">
          <dt>Thiết bị</dt><dd>${esc(kindName(g, kindOf(img)))} <span class="muted">· AI chắc ${Math.round((ai.confidence || 0) * 100)}%</span>${seqOf(img)?.note ? `<div class="small seq-note">${esc(seqOf(img).note)}</div>` : ''}</dd>
          <dt>SN</dt><dd>${sns.length ? sns.map((s) => `<b class="mono">${esc(s)}</b>`).join('<br>') : '<span class="muted">Chưa xác nhận</span>'}</dd>
          ${proof?.ref ? `<dt>REF</dt><dd>${esc(proof.ref)}</dd>` : ''}
          ${proof?.lot ? `<dt>LOT</dt><dd>${esc(proof.lot)}</dd>` : ''}
          <dt>Model</dt><dd>${esc(ai.model) || '–'}</dd>
          <dt>Năm SX</dt><dd>${esc(ai.year) || '–'} <span class="muted">${esc(ai.mfg_date)}</span></dd>
          <dt>Hãng</dt><dd>${esc(ai.maker) || '–'}</dd>
          <dt>Nước SX</dt><dd>${esc(ai.country) || '–'}</dd>
        </dl>
        ${ai.check ? `<details class="plain"><summary class="small">${icon('info')} Chi tiết kỹ thuật</summary><div class="small muted">${esc(ai.check)}</div></details>` : ''}
        <details class="plain" data-text ${ai.text || ai.has_text ? '' : 'hidden'}><summary class="small">Chữ AI đọc được</summary><pre class="small">${esc(ai.text || 'Đang tải…')}</pre></details>`
        : `<div class="muted">${esc(img.error || 'AI đang xử lý…')}</div>`}
      </div>
    </div>
    ${poolDialogRow(img)}
    <div class="row spread dlg-actions">
      <div class="row">
        ${img.has_main === false && img.status === 'done' ? '<span class="muted small">Ảnh lớn đã xoá sau khi AI đọc (server không lưu ảnh)</span>' : '<button type="button" class="ghost" data-act="retry">Cho AI đọc lại</button>'}
        ${img.has_original ? `<a class="btn ghost" target="_blank" href="/files/${img.id}/original">Mở ảnh gốc</a>` : ''}
      </div>
      <div class="row">
        <button type="button" class="danger" data-act="delete">Xoá ảnh…</button>
        <button type="button" data-close>Đóng</button>
      </div>
    </div>`, 'wide');
  if (img.status === 'done' && !ai.text) {
    api(`/api/images/${img.id}`).then((full) => {
      const local = S.images.find((i) => i.id === img.id);
      if (local && full.ai && local.attempt === full.attempt) local.ai = full.ai;
      const box = $('[data-text]', body);
      if (!box?.isConnected) return;
      box.hidden = !full.ai?.text;
      $('pre', box).textContent = full.ai?.text || '';
    }).catch(() => {});
  }
  $('[data-act="retry"]', body)?.addEventListener('click', async () => {
    const res = await retryImages([img]);
    if (res.sent) forgetImage(img.id);
    toast(retrySummary(res) || 'Không gửi được', !!res.failed);
    save();
    paintUnit(img.group_id, img.unit);
    startPolling();
    closeDialog();
  });
  $('[data-act="delete"]', body).addEventListener('click', () => deleteImage(img.id));
  bindPoolDialog(body, img);
}

// ---------------- upload manager ----------------

const UP = { queue: [], active: 0, total: 0, done: 0, bytes: 0, started: 0, failed: [], origQueue: [], origActive: 0, origTotal: 0, origDone: 0, offline: !navigator.onLine, waiting: 0 };
const MAX_UPLOAD_TRIES = 8;

window.addEventListener('beforeunload', (e) => {
  if (S.pending.some((p) => !p.failed) || UP.active) { e.preventDefault(); e.returnValue = ''; }
});
window.addEventListener('offline', () => { UP.offline = true; updateBar(); announce('Mất mạng – tạm dừng tải ảnh'); });
window.addEventListener('online', () => {
  UP.offline = false;
  announce('Có mạng lại – tiếp tục tải ảnh');
  for (const p of UP.queue) p.stage = 'Chờ tải';
  pump();
  updateBar();
});

const HASH_CHUNK = 40;

async function addFiles(g, unit, files) {
  files = [...files].filter(f => !f.name.startsWith('._'));
  noteRejects(g.id, files.filter((f) => !isImage(f)), 'Không phải file ảnh');
  files = files.filter(isImage);
  if (!files.length) return toast('Không có file ảnh nào (hỗ trợ JPG, PNG, HEIC, WEBP)', true);
  const heic = files.filter(isHeic);
  if (heic.length && !S.heic) {
    const skip = await ask(`Máy chủ chưa đọc được ${heic.length} ảnh HEIC`, '<p>Ảnh HEIC (iPhone) sẽ bị từ chối. Hãy chuyển sang JPEG, hoặc trên iPhone chọn Cài đặt → Camera → Định dạng → “Tương thích nhất”.</p>', { ok: `Bỏ ${heic.length} ảnh HEIC, tải phần còn lại`, cancel: 'Vẫn thử tải hết' });
    if (skip) {
      noteRejects(g.id, heic, 'Ảnh HEIC – máy chủ chưa hỗ trợ');
      files = files.filter((f) => !isHeic(f));
      if (!files.length) { paintUnit(g.id, unit); return; }
    }
  }
  const certId = S.cert.id;
  const batch = files.map((file) => ({ tmp: uid('t'), certId, groupId: g.id, unit, file, stage: 'Chờ kiểm tra trùng', pct: 0 }));
  S.pending.push(...batch);
  UP.total += batch.length;
  UP.started ||= Date.now();
  paintUnit(g.id, unit);
  updateBar();
  const seen = new Set();
  let skipped = 0;
  for (let i = 0; i < batch.length; i += HASH_CHUNK) {
    const chunk = batch.slice(i, i + HASH_CHUNK);
    await mapLimit(chunk, 4, async (p) => {
      p.sha = await fileHash(p.file).catch(() => null);
    });
    // The server also deduplicates on upload. A slow preflight must not block the rest of the folder.
    const hashes = [...new Set(chunk.map((p) => p.sha).filter(Boolean))];
    const dup = hashes.length ? await api(`/api/certs/${certId}/images/check`, {
      method: 'POST', json: { hashes }, signal: AbortSignal.timeout?.(15000),
    }).catch(() => ({})) : {};
    const drop = [];
    for (const p of chunk) {
      if (!p.sha) {
        p.failed = true;
        p.error = 'Không đọc được ảnh trên máy. Kiểm tra quyền đọc hoặc tải ảnh về máy rồi thử lại.';
        UP.failed.push(p);
        UP.toldFailed = false;
      } else if (dup[p.sha] || seen.has(p.sha)) drop.push(p);
      else {
        seen.add(p.sha);
        p.stage = 'Chờ tải';
        UP.queue.push(p);
      }
    }
    if (drop.length) {
      S.pending = S.pending.filter((p) => !drop.includes(p));
      UP.total -= drop.length;
      skipped += drop.length;
    }
    pump();
    if (S.cert?.id === certId) paintUnit(g.id, unit);
    updateBar();
  }
  if (skipped) toast(`Bỏ qua ${skipped} ảnh đã upload trước đó hoặc chọn trùng (file y hệt)`);
}

async function mapLimit(items, limit, fn) {
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) await fn(items[next++]);
  }));
}

function dropQueued(pred) {
  const dropped = UP.queue.filter(pred);
  if (!dropped.length) return;
  UP.queue = UP.queue.filter((p) => !pred(p));
  S.pending = S.pending.filter((p) => !dropped.includes(p));
  UP.total -= dropped.length;
  updateBar();
}

function pump() {
  if (UP.offline) return;
  while (UP.active < UPLOAD_CONCURRENCY && UP.queue.length) {
    UP.active++;
    uploadOne(UP.queue.shift());
  }
}

function retryUpload(ps) {
  for (const p of ps) {
    if (!p.failed) continue;
    Object.assign(p, { failed: false, tries: 0, error: '', stage: 'Chờ tải', pct: 0 });
    UP.failed = UP.failed.filter((x) => x !== p);
    UP.queue.push(p);
    UP.started ||= Date.now();
    paintUnit(p.groupId, p.unit);
  }
  UP.toldFailed = false;
  pump();
  updateBar();
}

function dropFailed(ps) {
  S.pending = S.pending.filter((p) => !ps.includes(p));
  UP.failed = UP.failed.filter((p) => !ps.includes(p));
  for (const p of ps) paintUnit(p.groupId, p.unit);
  updateBar();
}

function paintPending(p) {
  const el = $(`[data-tmp="${p.tmp}"]`);
  if (!el) return;
  $('.badge', el).textContent = p.stage;
  $('.bar', el).style.width = `${p.pct}%`;
}

async function uploadOne(p) {
  p.active = true;
  let outcome = 'ok';
  try {
    p.stage = 'Đang nén…';
    paintUnit(p.groupId, p.unit);
    if (!p.sha) {
      try { p.sha = await fileHash(p.file); }
      catch { throw Object.assign(new Error('Không đọc được ảnh trên máy. Hãy chọn lại ảnh.'), { local: true }); }
    }
    p.exif ??= await exifTime(p.file);
    p.blob ||= await compress(p.file);
    const sameAsOriginal = p.blob === p.file;
    const fd = new FormData();
    fd.append('file', p.blob, sameAsOriginal ? p.file.name : p.file.name.replace(/\.[^.]+$/, '') + '.jpg');
    if (sameAsOriginal && S.store !== 'none') fd.append('is_original', '1');
    fd.append('group_id', p.groupId);
    fd.append('unit', p.unit);
    fd.append('sha256', p.sha);
    fd.append('filename', p.file.name);
    fd.append('original_size', p.file.size);
    fd.append('last_modified', p.file.lastModified || 0);
    if (p.exif) fd.append('exif_time', p.exif);
    if (p.groupId === POOL_ID) { fd.append('pool_path', p.file.poolPath || p.file.name); fd.append('pool_seq', p.file.poolSeq || 0); }
    const img = await xhr('POST', `/api/certs/${p.certId}/images`, fd, (pct) => {
      p.stage = `Đang tải ${pct}%`;
      p.pct = pct;
      paintPending(p);
    });
    UP.bytes += p.blob.size;
    if (S.cert?.id === p.certId && p.groupId !== POOL_ID && !S.cert.data.groups.some((x) => x.id === p.groupId)) {
      if (!img.duplicate) await api(`/api/images/${img.id}`, { method: 'DELETE' }).catch(() => {});
      return;
    }
    trainKeep(p.certId, img.id, p.blob);
    if (S.cert?.id === p.certId && !S.images.find((i) => i.id === img.id)) S.images.push(img);
    if (S.store !== 'none' && !img.duplicate && !img.has_original) {
      UP.origQueue.push({ id: img.id, file: p.file, tries: 0 });
      UP.origTotal++;
      pumpOriginals();
    }
    startPolling();
  } catch (e) {
    const transient = !e.local && (!e.status || e.status >= 500 || e.status === 408 || e.status === 429);
    p.pct = 0;
    if (transient && (UP.offline || !navigator.onLine)) {
      outcome = 'retry';
      p.stage = 'Chờ có mạng';
      UP.queue.unshift(p);
    } else if (transient && (p.tries = (p.tries || 0) + 1) < MAX_UPLOAD_TRIES) {
      outcome = 'retry';
      const delay = Math.min(120000, 2000 * 2 ** (p.tries - 1)) * (0.8 + Math.random() * 0.4);
      p.stage = `Lỗi mạng, thử lại sau ${fmtDuration(delay / 1000)}`;
      UP.waiting++;
      setTimeout(() => { UP.waiting--; UP.queue.unshift(p); pump(); updateBar(); }, delay);
    } else {
      outcome = 'failed';
      Object.assign(p, { failed: true, error: transient ? `Mất kết nối sau ${p.tries} lần thử` : e.message, blob: null });
      UP.failed.push(p);
      if (!transient) noteRejects(p.groupId, [p.file], e.message);
    }
  } finally {
    p.active = false;
    UP.active--;
    if (outcome === 'ok') {
      S.pending = S.pending.filter((x) => x !== p);
      p.blob = null;
      UP.done++;
    }
    if (S.cert?.id === p.certId) paintUnit(p.groupId, p.unit);
    updateBar();
    pump();
  }
}

function pumpOriginals() {
  while (UP.origActive < ORIGINAL_CONCURRENCY && UP.origQueue.length && !UP.queue.length) {
    UP.origActive++;
    uploadOriginal(UP.origQueue.shift());
  }
  if (UP.origQueue.length && UP.queue.length) setTimeout(pumpOriginals, 1500);
}

async function uploadOriginal(job) {
  try {
    const fd = new FormData();
    fd.append('file', job.file, job.file.name);
    const img = await xhr('PUT', `/api/images/${job.id}/original`, fd);
    const local = S.images.find((i) => i.id === job.id);
    if (local) Object.assign(local, img);
    UP.origDone++;
  } catch (e) {
    if (++job.tries < 3) UP.origQueue.push(job);
    else { UP.origDone++; toast(`Không tải được ảnh gốc ${job.file.name}`, true); }
  } finally {
    UP.origActive--;
    updateBar();
    pumpOriginals();
  }
}

const fmtDuration = (sec) => (sec >= 90 ? `${Math.round(sec / 60)} phút` : `${Math.max(1, Math.round(sec))} giây`);

function readingEta(certId, completed, remaining, uploading) {
  // New uploads increase the queue while AI is already working. Count completions, not the drop from peak queue size.
  if (!remaining) { UP.aiStart = null; return ''; }
  if (!UP.aiStart || UP.aiStart.certId !== certId || completed < UP.aiStart.completed) {
    UP.aiStart = { certId, t: Date.now(), completed };
  }
  const done = completed - UP.aiStart.completed;
  if (uploading || done < 3) return '';
  return ` · còn khoảng ${fmtDuration((Date.now() - UP.aiStart.t) / 1000 * remaining / done)}`;
}

function updateBar() {
  const bar = uploadBar;
  const left = S.pending.filter((p) => !p.failed).length;
  const failed = UP.failed.length;
  const busy = left || UP.queue.length || UP.active || UP.waiting;
  const origBusy = UP.origQueue.length || UP.origActive;
  const certImgs = S.cert ? S.images : [];
  const aiLeft = certImgs.filter((i) => i.status === 'pending' || i.status === 'analyzing').length;
  const aiErr = certImgs.filter((i) => i.status === 'error');
  if (!busy) {
    if (failed && !UP.toldFailed) {
      UP.toldFailed = true;
      const why = [...new Set(UP.failed.map((p) => p.error).filter(Boolean))];
      toast(`${failed} ảnh chưa tải lên được${why.length === 1 ? `: ${why[0]}` : ''} – bấm “Thử lại” trên thanh tiến độ hoặc trên ô ảnh đỏ`, true);
    } else if (UP.done && !failed) announce(`Đã tải xong ${UP.done} ảnh`);
    Object.assign(UP, { total: 0, done: 0, bytes: 0, started: 0 });
  }
  if (!origBusy) UP.origTotal = UP.origDone = 0;
  if (!busy && !origBusy && !aiLeft && !failed) {
    bar.hidden = true;
    UP.aiStart = null;
    return;
  }
  bar.hidden = false;
  let eta = '';
  if (busy && UP.done >= 3 && UP.started && !UP.offline) {
    const per = (Date.now() - UP.started) / 1000 / UP.done;
    eta = ` · còn khoảng ${fmtDuration(per * left)}`;
  }
  const total = certImgs.length;
  const aiEta = readingEta(S.cert?.id, total - aiLeft - aiErr.length, aiLeft, busy);
  const upTotal = UP.done + failed + left;
  bar.innerHTML = `
    ${UP.offline && busy ? `<div class="bar-alert warning">${icon('alert')} Mất mạng – đã tạm dừng. Ảnh sẽ tự tải tiếp khi có mạng lại.</div>` : ''}
    ${busy || failed ? `<div><b>Tải ảnh:</b> <span class="success-text">${UP.done} xong</span>${failed ? ` · <span class="danger-text">${failed} lỗi</span>` : ''} · ${left} còn lại${eta}${UP.bytes ? ` <span class="muted">(${(UP.bytes / 1048576).toFixed(0)} MB)</span>` : ''}</div>
      <div class="progress stacked" role="progressbar" aria-label="Tải ảnh" aria-valuemin="0" aria-valuemax="${upTotal}" aria-valuenow="${UP.done}">
        <div style="width:${upTotal ? (UP.done / upTotal) * 100 : 0}%"></div><div class="bad" style="width:${upTotal ? (failed / upTotal) * 100 : 0}%"></div></div>` : ''}
    ${failed ? `<div class="row bar-row"><button type="button" class="small" data-bar="retry-up">Thử lại ${failed} ảnh lỗi</button><button type="button" class="small ghost" data-bar="drop-up">Bỏ qua</button></div>` : ''}
    ${aiLeft ? `<div class="bar-sec"><b>AI đang đọc tem</b> ${total - aiLeft}/${total}${aiEta}</div>
      <div class="progress" role="progressbar" aria-label="AI đọc tem" aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${total - aiLeft}"><div style="width:${total ? ((total - aiLeft) / total) * 100 : 0}%"></div></div>` : ''}
    ${aiErr.length ? `<div class="row bar-row"><span class="danger-text small">${icon('alert')} ${aiErr.length} ảnh AI đọc lỗi</span><button type="button" class="small ghost" data-bar="retry-ai">Đọc lại ${aiErr.length} ảnh lỗi</button></div>` : ''}
    ${origBusy ? `<div class="bar-sec muted">Ảnh gốc (chạy ngầm) ${UP.origDone}/${UP.origTotal}</div><div class="progress"><div style="width:${UP.origTotal ? (UP.origDone / UP.origTotal) * 100 : 0}%"></div></div>` : ''}
    <div class="small muted bar-sec">${busy || origBusy ? 'Giữ tab này mở đến khi tải xong. Bạn có thể sang bước Duyệt chứng thư trong lúc chờ.'
      : failed ? `Còn ${failed} ảnh chưa lên server – bấm “Thử lại”, hoặc kéo thả lại các ảnh này.`
      : 'Ảnh đã lên hết, có thể đóng tab – AI vẫn đọc tiếp trên server.'}</div>`;
  $('[data-bar="retry-up"]', bar)?.addEventListener('click', () => retryUpload([...UP.failed]));
  $('[data-bar="drop-up"]', bar)?.addEventListener('click', () => dropFailed([...UP.failed]));
  $('[data-bar="retry-ai"]', bar)?.addEventListener('click', async (e) => {
    const res = await withBusy(e.currentTarget, 'Đang gửi…', () => retryImages(aiErr));
    toast(retrySummary(res), !!res.failed);
    startPolling();
  });
}

async function fileHash(file) {
  if (window.crypto?.subtle) {
    const buf = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
    return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
  }
  return `${file.name}-${file.size}-${file.lastModified}`;
}

// Capture time (DateTimeOriginal + SubSecTimeOriginal) from a JPEG / HEIC file's EXIF, in seconds; 0 if absent.
// Read before compress(): the recompressed upload has no EXIF.
async function exifTime(file) {
  try {
    const buf = new Uint8Array(await file.slice(0, 512 * 1024).arrayBuffer());
    let at = -1;
    for (let i = 0; i + 10 < buf.length; i++) {
      if (buf[i] === 0x45 && buf[i + 1] === 0x78 && buf[i + 2] === 0x69 && buf[i + 3] === 0x66 && buf[i + 4] === 0 && buf[i + 5] === 0
        && ((buf[i + 6] === 0x49 && buf[i + 7] === 0x49) || (buf[i + 6] === 0x4d && buf[i + 7] === 0x4d))) { at = i + 6; break; }
    }
    if (at < 0) return 0;
    const v = new DataView(buf.buffer, at);
    const le = v.getUint16(0) === 0x4949;
    const u16 = (o) => v.getUint16(o, le), u32 = (o) => v.getUint32(o, le);
    const ifd = (o) => { const n = u16(o); const out = {}; for (let k = 0; k < n; k++) { const e = o + 2 + k * 12; out[u16(e)] = { type: u16(e + 2), count: u32(e + 4), off: e + 8 }; } return out; };
    const str = (e) => { if (!e) return ''; const p = e.count > 4 ? u32(e.off) : e.off; let s = ''; for (let k = 0; k < e.count - 1; k++) s += String.fromCharCode(v.getUint8(p + k)); return s; };
    const ifd0 = ifd(u32(4));
    const exif = ifd0[0x8769] ? ifd(u32(ifd0[0x8769].off)) : {};
    const raw = str(exif[0x9003]) || str(exif[0x9004]);
    const m = raw.match(/^(\d{4}):(\d{2}):(\d{2}) (\d{2}):(\d{2}):(\d{2})/);
    if (!m) return 0;
    const sub = Number(`0.${(str(exif[0x9291]) || '0').replace(/\D/g, '') || '0'}`);
    return new Date(+m[1], m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime() / 1000 + sub;
  } catch (_) {
    return 0;
  }
}

const COMPRESS_WORKER_SRC = `
self.onmessage = async ({ data: { id, file, max, quality } }) => {
  try {
    const bmp = await createImageBitmap(file);
    const scale = Math.min(1, max / Math.max(bmp.width, bmp.height));
    const canvas = new OffscreenCanvas(Math.round(bmp.width * scale), Math.round(bmp.height * scale));
    canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
    bmp.close();
    self.postMessage({ id, blob: await canvas.convertToBlob({ type: 'image/jpeg', quality }) });
  } catch (e) {
    self.postMessage({ id, error: String(e) });
  }
};`;
const compressPool = { workers: [], next: 0, waiting: new Map() };

function compressInWorker(file) {
  if (!window.Worker || !window.OffscreenCanvas) return null;
  if (!compressPool.workers.length) {
    const url = URL.createObjectURL(new Blob([COMPRESS_WORKER_SRC], { type: 'text/javascript' }));
    const n = Math.min(4, Math.max(2, (navigator.hardwareConcurrency || 4) - 1));
    for (let i = 0; i < n; i++) {
      const w = new Worker(url);
      w.onmessage = ({ data }) => {
        const done = compressPool.waiting.get(data.id);
        compressPool.waiting.delete(data.id);
        done?.(data.blob || null);
      };
      compressPool.workers.push(w);
    }
  }
  const id = uid('z');
  const worker = compressPool.workers[compressPool.next++ % compressPool.workers.length];
  return new Promise((resolve) => {
    compressPool.waiting.set(id, resolve);
    worker.postMessage({ id, file, max: MAX_SIDE, quality: 0.85 });
  });
}

async function compress(file) {
  if (file.type === 'image/jpeg' && file.size < 600 * 1024) return file;
  const viaWorker = compressInWorker(file);
  if (viaWorker) {
    const blob = await viaWorker;
    if (blob) return blob.size < file.size ? blob : file;
  }
  try {
    const bmp = await createImageBitmap(file);
    const scale = Math.min(1, MAX_SIDE / Math.max(bmp.width, bmp.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(bmp.width * scale);
    canvas.height = Math.round(bmp.height * scale);
    canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
    bmp.close && bmp.close();
    const blob = await new Promise((res) => canvas.toBlob(res, 'image/jpeg', 0.85));
    return blob && blob.size < file.size ? blob : file;
  } catch (_) {
    return file;
  }
}

function xhr(method, url, body, onProgress) {
  return new Promise((resolve, reject) => {
    const req = new XMLHttpRequest();
    req.open(method, url);
    req.responseType = 'json';
    if (onProgress) req.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100));
    req.onload = () => {
      if (req.status === 401) { showLogin(); return reject(Object.assign(new Error('Phiên đăng nhập đã hết hạn'), { status: 401 })); }
      if (req.status >= 200 && req.status < 300) resolve(req.response);
      else reject(Object.assign(new Error(req.response?.detail || `HTTP ${req.status}`), { status: req.status }));
    };
    req.onerror = () => reject(new Error('Mất kết nối mạng'));
    req.timeout = 180000;
    req.ontimeout = () => reject(new Error('Mất kết nối mạng (timeout)'));
    req.send(body);
  });
}

// ---------------- polling ----------------

let pollTimer = null;
let pollDue = 0;
const hasWorkInProgress = () => S.images.some((i) => i.status === 'pending' || i.status === 'analyzing') || S.pending.some((p) => !p.failed);

let polling = false;
let dragging = false;
let reviewDirty = false;
let reviewRenderedAt = 0;

// 2s while uploads / AI reads are running, 8s otherwise (15s in a background tab)
function startPolling(delay = 2000) {
  // A continuous stream of completed uploads must not keep resetting the 2s timer.
  const due = Date.now() + delay;
  if (pollTimer && pollDue <= due) return;
  if (pollTimer) clearTimeout(pollTimer);
  pollDue = due;
  pollTimer = setTimeout(pollOnce, delay);
}

async function pollOnce() {
  pollTimer = null;
  if (!S.cert) return;
  if (polling) return startPolling();
  polling = true;
  try {
    if (await fetchImages()) {
      renderSide();
      await autoDetectModels();
      if (S.step === 2) { S.cert.data.groups.forEach((g) => { for (let u = -1; u < g.units; u++) paintUnit(g.id, u); }); paintPool(); }
      if (S.step === 3 && !dragging && syncChips()) reviewDirty = true;
    }
    const idle = !hasWorkInProgress();
    if (reviewDirty && S.step === 3 && !dragging && !document.querySelector('dialog[open]') && !document.activeElement?.matches?.('select, input')
        && (idle || Date.now() - reviewRenderedAt > (S.images.length > 150 ? 6000 : 2000))) {
      reviewDirty = false;
      reviewRenderedAt = Date.now();
      renderReview();
    }
    updateBar();
  } catch (_) { /* retry next tick */ } finally {
    polling = false;
  }
  if (S.cert && !pollTimer) startPolling(hasWorkInProgress() || reviewDirty ? 2000 : document.hidden ? 15000 : 8000);
}

const normModel = (s) => (s || '').toUpperCase().replace(/[^0-9A-Z]/g, '');

async function autoDetectModels() {
  for (const g of S.cert.data.groups) {
    if (g.model_key) continue;
    const mains = S.images.filter((i) => i.group_id === g.id && i.status === 'done' && i.ai?.kind === 'main' && i.ai.model);
    if (!mains.length) continue;
    let match = null;
    for (const img of mains) {
      const m = normModel(img.ai.model);
      if (!m) continue;
      match = S.catalog.find((c) => normModel(c.key) === m || normModel(c.model) === m)
        || S.catalog.find((c) => {
          const cm = normModel(c.model);
          return cm.length >= 3 && m.length >= 3 && (m.includes(cm) || cm.includes(m));
        });
      if (match) break;
    }
    if (!match) {
      if (!g.unknownModel) {
        g.unknownModel = mains[0].ai.model;
        toast(`AI đọc được model “${mains[0].ai.model}” nhưng chưa có trong danh mục sản phẩm. Thêm model ở trang Danh mục sản phẩm rồi chọn lại.`, true);
        save();
      }
      continue;
    }
    g.model_key = match.key;
    g.item = clone(match);
    delete g.unknownModel;
    resetGroupChips(g);
    await saveNow();
    const res = await retryImages(S.images.filter((i) => i.group_id === g.id));
    toast(`AI đã nhận ra model ${match.key}. ${retrySummary(res)}`);
    startPolling();
    if (S.step === 2) renderGroups();
  }
}

// ---------------- step 3: review ----------------

function certificateLines(lines) {
  return lines.map(([text, style]) => `<div class="line">${style === true ? `<b>${esc(text)}</b>` : style === 'italic' ? `<i>${esc(text)}</i>` : esc(text)}</div>`).join('');
}

function certificateHead({ info = {}, count_label }) {
  return `<h1>CHỨNG THƯ GIÁM ĐỊNH</h1>
    <div class="center">Số: ${esc(info.so)} · Ngày: ${esc(info.ngay)}</div>
    <h3>THÔNG TIN CHUNG</h3>
    <table class="info">
      <tr><td>Đơn vị yêu cầu giám định:</td><td><b>${esc(info.don_vi)}</b></td></tr>
      <tr><td>Tên hàng:</td><td>${esc(info.ten_hang)}</td></tr>
      <tr><td>Số lượng:</td><td>${esc(count_label)}</td></tr>
      <tr><td>Nội dung yêu cầu giám định:</td><td>${esc(info.noi_dung)}</td></tr>
    </table>
    <h3>KẾT QUẢ GIÁM ĐỊNH</h3>
    <p>Theo yêu cầu của ${esc(info.cong_ty_yc || info.don_vi)}, chúng tôi - Giám định viên đã tiến hành kiểm tra thực tế toàn bộ hàng hóa nêu trên. Kết quả như sau:</p>
    <p><b>Bao bì:</b> ${esc(info.bao_bi)}</p>
    <p><b>${esc(info.de_muc_kq)}</b></p>`;
}

function serialTable(sns) {
  const rows = [];
  for (let start = 0; start < sns.length; start += 4) {
    rows.push(`<tr>${sns.slice(start, start + 4).map((sn, i) =>
      `<td>${start + i + 1}</td><td class="mono">${esc(sn || '—')}</td>`).join('')}</tr>`);
  }
  return `<table class="sn-grid"><thead><tr>${'<th>STT</th><th>Serial</th>'.repeat(4)}</tr></thead><tbody>${rows.join('')}</tbody></table>`;
}

function certificateEnd({ info = {}, appendix }) {
  return `<p><b>Tình trạng:</b> ${esc(info.tinh_trang)}</p>
    <table class="info">
      <tr><td>Địa điểm giám định:</td><td>${esc(info.dia_diem)}</td></tr>
      <tr><td>Thời gian giám định:</td><td>${esc(info.thoi_gian)}</td></tr>
    </table>
    <table class="info signatures"><tr>
      <td class="center"><b>GIÁM ĐỊNH VIÊN</b><br><br><br>${esc(info.gdv)}</td>
      <td class="center"><b>GIÁM ĐỐC</b><br><br><br>${esc(info.giam_doc)}</td>
    </tr></table>
    ${appendix?.length ? `<h2 class="center appendix-title">PHỤ LỤC SERIAL NUMBER</h2>
      ${appendix.map((a) => `<div class="appendix-item"><b>${esc(a.title)}</b>${a.code ? `<div>${esc(a.code)}</div>` : ''}
        ${(a.lot_lines || []).map(line => `<div>${esc(line)}</div>`).join('')}
        ${serialTable(a.sns)}</div>`).join('')}` : ''}`;
}

const reviewReasons = {
  model: 'Model khớp duy nhất với cấu hình', ref: 'REF khớp duy nhất với cấu hình',
  document: 'SN khớp với hồ sơ', duplicate: 'SN đã có ở dòng khác',
  unsupported: 'Mã đọc được chưa có ký hiệu xác nhận', disagree: 'Hai lần đọc tem không khớp',
  ambiguous: 'Chưa đủ căn cứ để chọn dòng', full: 'Dòng khớp mã đã đủ SN',
};

function showAstraFindings(data) {
  const cert = S.cert;
  const revision = data?.revision;
  const previous = S.astraReview;
  if (previous && previous.cert === cert && revision === previous.revision && previous.root?.isConnected) return;
  const affected = new Set();
  for (const note of $$('#step [data-astra-note]')) {
    const tr = note.closest('tr');
    if (tr) {
      tr.classList.remove('astra-issue');
      affected.add(tr.closest('[data-review]'));
    }
    note.remove();
  }
  S.astraReview = null;
  if (cert && revision && Array.isArray(data.findings) && [3, 4].includes(S.step)) {
    const root = $('#step .doc');
    const name = data.provider === 'claude' ? 'Claude Code' : data.provider === 'codex' ? 'Codex' : 'Astra';
    const review = S.astraReview = { cert, revision, root, name, epoch: S.reviewEpoch };
    for (const f of data.findings.slice(0, 5)) {
      const g = cert.data.groups[f.group - 1];
      const img = S.images.find(i => i.id === f.image && i.group_id === g?.id && i.status === 'done' && !i.purged);
      if (!g?.item || !img || !Object.hasOwn(reviewReasons, f.reason) || cert.data.userSkip?.[img.id]) continue;
      const rowKey = n => n === 1 ? 'main' : g.item.phu_kien?.[n - 2]?.key;
      const key = rowKey(f.row);
      const chip = cert.data.chips[cert.data.placed[img.id]];
      const current = chip ? chipRow(g, chip.id) : Object.keys(g.facts || {}).find(k => g.facts[k].some(x => x.image === img.id));
      if ((chip && (touched(chip) || !chip.images?.includes(img.id))) || (current || null) !== (rowKey(f.current) || null)) continue;
      if (!key || !g.cells?.[key]?.length || g.overrides?.[key]?.keep_doc) continue;
      const tr = S.step === 3 ? $(`[data-review="${CSS.escape(g.id)}"] tr[data-key="${CSS.escape(key)}"]`)
        : document.getElementById(`row-${g.id}-${key}`);
      const tools = tr && $('.review-tools', tr);
      if (!tools) continue;
      const suggest = f.suggest && (!chip || chip.images.length === 1);
      const from = current ? kindName(g, current) : 'Chưa xếp';
      const value = { model: img.ai?.model, ref: proofOf(img)?.ref, document: proofOf(img)?.sn?.[0] }[f.reason];
      const summary = `${name} · Ảnh ${f.photo}: ${reviewReasons[f.reason]}${value ? ` (${value})` : ''}${f.visual === 1 ? ' · Đã đọc lại' : ''}`;
      const detail = suggest ? `${from} → ${kindName(g, key)}` : 'Kiểm tra trên ảnh trước khi sửa';
      const note = document.createElement('div');
      note.dataset.astraNote = '';
      note.className = 'row tight small astra-note';
      note.innerHTML = `<span><b>${esc(summary)}</b><br>${esc(detail)}</span><button type="button" class="link-btn">${suggest ? 'Xem đề xuất' : 'Kiểm tra ảnh'}</button>`;
      $('button', note).onclick = () => {
        if (review.cert !== S.cert || S.astraReview !== review) return;
        if (S.step === 4) {
          S.focusRow = { group: g.id, key };
          (S.reviewFilter ||= {})[g.id] = 'all';
          location.hash = `#/cert/${cert.id}/3`;
          return;
        }
        const proof = proofOf(img);
        const ai = img.ai || {};
        const label = chip || { id: uid('c'), images: [img.id], src: 'manual', sn: proof?.sn?.[0] || '',
          ref: proof?.ref || '', lot: proof?.lot || '', year: ai.year || '', model: ai.model || '',
          maker: ai.maker || '', country: ai.country || '', kind: key };
        const col = pickColumn(g, key, -1);
        const target = suggest ? `${key}|${Math.max(0, col)}` : chip ? chipLocation(g, chip.id) : current ? `${current}|0` : 'tray';
        chipDialog(g, label, null, target, { review, image: img.id, summary, detail });
      };
      tools.prepend(note);
      tr.classList.add('astra-issue');
      affected.add(tr.closest('[data-review]'));
    }
  }
  for (const card of affected) if (card) updateReviewProgress(card);
  const clean = $('#step [data-no-warnings]');
  if (clean) clean.hidden = !!$('#step [data-astra-note]');
  if (S.step === 4 && affected.size) renderSide();
}

function renderReview() {
  syncChips();
  const d = S.cert.data;
  const focusKey = document.activeElement?.dataset?.focus;
  const scrollY = window.scrollY;
  const expanded = new Set($$('#step details[open][id]').map(el => el.id));
  const waiting = S.images.filter((i) => i.status === 'pending' || i.status === 'analyzing').length;
  $('#step').innerHTML = `
    <article class="doc review-doc">
      <div class="row spread review-intro"><b>Bản nháp</b>
        <span class="small muted" id="review-state" role="status">Đang cập nhật nội dung…</span>
        <button type="button" id="review-info" class="link-btn">Sửa thông tin chung</button>
      </div>
      <div id="review-head">${certificateHead({info:d.info, count_label:d.info?.so_luong})}</div>
      ${waiting ? `<div class="banner info" role="status">AI còn đang đọc ${waiting} ảnh.</div>` : ''}
      ${d.groups.map((g, i) => reviewCard(g, i)).join('') || '<div class="muted">Chưa có thiết bị.</div>'}
      <div id="review-end"></div>
    </article>
    <div class="actionbar">
      <a class="btn ghost back" href="#/cert/${S.cert.id}/2">${icon('left')}<span class="back-lbl"> Thiết bị & ảnh</span></a>
      <a class="btn" href="#/cert/${S.cert.id}/4">Xem trước & xuất ${icon('right')}</a>
    </div>`;
  $('#review-info').addEventListener('click', () => infoDialog(renderReview));
  $$('#step details[id]').forEach(el => { if (expanded.has(el.id)) el.open = true; });
  d.groups.forEach(bindReview);
  window.refreshAstra?.();
  if (!S.focusRow && focusKey) {
    window.scrollTo(0, scrollY);
    $(`[data-focus="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
  }
  return fillReviewChecks();
}

let checksSeq = 0;
async function fillReviewChecks() {
  const seq = ++checksSeq;
  const cert = S.cert;
  const stale = () => seq !== checksSeq || S.step !== 3 || S.cert !== cert;
  let p;
  try {
    await saveNow({ strict: true });
    if (stale()) return;
    p = await api(`/api/certs/${cert.id}/preview`);
  } catch {
    if (stale()) return;
    $('#review-state').innerHTML = '<button type="button" class="ghost small">Chưa cập nhật được bản nháp. Thử lại</button>';
    $('#review-state button').onclick = fillReviewChecks;
    return;
  }
  if (stale()) return;
  $('#review-state').textContent = 'Mở “Đối chiếu tem” dưới từng dòng để kiểm tra ảnh.';
  $('#review-head').innerHTML = certificateHead(p);
  $('#review-end').innerHTML = certificateEnd(p);
  for (const row of p.rows) {
    const card = $(`[data-review="${CSS.escape(row.group_id)}"]`);
    const el = card && $(`[data-checks="${CSS.escape(row.key)}"]`, card);
    if (!el) continue;
    const count = (row.checks || []).find(c => c.field === 'SN');
    const issues = (row.issues || []).filter((x) => !count || !/ SN\)$/.test(x.text));
    el.innerHTML = checkTags(row.checks, { group: row.group_id, row: row.key }, issues);
    const tr = el.closest('tr');
    $('[data-output]', tr).innerHTML = certificateLines(row.lines);
    $('[data-qty]', tr).textContent = row.qty;
    const hasIssue = issues.length > 0 || !!tr.querySelector('.chip.st-warning, .chip.st-danger, [data-tem-yes]');
    tr?.classList.toggle('has-issue', hasIssue);
    const pill = $('[data-pill]', tr);
    if (pill && count) {
      const [n, need] = count.value.split('/').map(Number);
      tr.classList.toggle('done', n === need);
      tr.classList.toggle('open', n !== need);
      pill.outerHTML = snBadge(n, need, hasIssue);
    } else if (pill && row.checks?.some(c => c.field === 'Tem')) {
      const seen = row.checks.some(c => c.field === 'Tem' && c.status === 'ok');
      tr.classList.toggle('done', seen);
      tr.classList.toggle('open', !seen);
      pill.outerHTML = labelBadge(seen, hasIssue);
    }
  }
  for (const card of $$('[data-review]')) updateReviewProgress(card);
  if (S.focusRow) {
    const tr = $(`[data-review="${CSS.escape(S.focusRow.group)}"] tr[data-key="${CSS.escape(S.focusRow.key)}"]`);
    S.focusRow = null;
    if (tr) {
      const box = $('.evidence', tr);
      if (box) box.open = true;
      tr.scrollIntoView({ block: 'start' });
      tr.classList.add('pulse');
      ($('summary', tr) || $('button', tr))?.focus({ preventScroll: true });
    }
  }
}

const statusIcon = { success: 'check', warning: 'alert', danger: 'alert', neutral: 'edit' };
const statusBadgeHtml = ([cls, text], attr = '') => `<span class="badge ${cls}" ${attr}>${icon(statusIcon[cls])}${esc(text)}</span>`;
const lvl = (l) => (l === 'bad' ? 'danger' : l === 'warn' ? 'warning' : 'neutral');

function updateReviewProgress(card) {
  const trs = $$('.matrix tbody tr[data-key]', card);
  const open = trs.filter((tr) => tr.matches('.has-issue,.astra-issue') || !tr.classList.contains('done')).length;
  const tab = $('[data-filter="issues"] .count', card);
  if (tab) tab.textContent = open;
  card.classList.toggle('no-open', open === 0);
  renderSide();
  card.classList.toggle('filter-issues', !!$('.matrix.only-issues', card));
}

function checkTags(checks, ctx, issues) {
  const fields = (checks || []).filter((c) => c.field !== 'SN');
  const attrs = (c, choice) => ctx ? `data-decide="${esc(c.key)}" data-choice="${choice}" data-group="${esc(ctx.group)}" data-row="${esc(ctx.row)}" data-image="${esc(c.image)}"` : 'disabled';
  const decisions = fields.filter(c => c.status === 'replaced');
  const chosen = fields.filter(c => c.status === 'override' || c.status === 'kept');
  const problems = (issues || []).filter(x => !decisions.some(c => x.text.startsWith(`${c.field}:`) && x.text.endsWith('cần xác nhận')));
  if (!decisions.length && !chosen.length && !problems.length) return '';
  return `<div class="checklist">
    ${problems.map(x => `<div class="issue ${lvl(x.level)}-text">${esc(x.text)}</div>`).join('')}
    ${decisions.length ? `<div class="decide">
      <b>Chọn giá trị ghi vào chứng thư</b>
      ${decisions.map(c => `<div class="field-choice" role="group" aria-label="${esc(c.field)}">
        <span>${esc(c.field)}</span>
        <button type="button" class="small ghost" ${attrs(c, 'doc')}><span>Hồ sơ</span>${esc(c.doc)}</button>
        <button type="button" class="small ghost" ${attrs(c, 'image')}><span>Tem</span>${esc(c.image)}</button>
      </div>`).join('')}</div>` : ''}
    ${chosen.map(c => `<div class="note">${esc(c.field)} · ${c.status === 'kept' ? 'Đã giữ hồ sơ' : 'Đã dùng tem'}
      <button type="button" class="link-btn" ${attrs(c, '')}>Đổi</button></div>`).join('')}
  </div>`;
}

document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-decide]');
  if (!b || !S.cert) return;
  const g = S.cert.data.groups.find((x) => x.id === b.dataset.group);
  if (!g) return;
  const ov = ((g.overrides ||= {})[b.dataset.row] ||= {});
  const decide = (ov.decide ||= {});
  if (b.dataset.choice) decide[b.dataset.decide] = { choice: b.dataset.choice, image: b.dataset.image };
  else delete decide[b.dataset.decide];
  if (b.dataset.choice === 'image') ov.keep_doc = false;
  if (!b.dataset.choice) ov.keep_doc = false;
  save();
  if (S.step === 4) renderPreview();
  else fillReviewChecks();
});

const MATCH_LABEL = { glossary: 'khớp theo tên thiết bị trên tem', lookup: 'tra cứu mã trên internet', llm: 'AI đối chiếu tên trên tem', learned: 'đã học từ lần xếp tay trước' };

function learnPlacement(g, chip, key) {
  if (!chip?.images?.length || chip.src !== 'ai') return;
  const acc = (g.item?.phu_kien || []).find((a) => a.key === key);
  const name = key === 'main' ? '__main__' : accName(acc || {});
  if (!name) return;
  api('/api/learn', { method: 'POST', json: { image_ids: chip.images, name } }).catch(() => {});
}

// [class, badge text, long text] or null when the chip needs nothing
function chipStatus(chip) {
  const dup = chip.dupOf && S.cert.data.chips[chip.dupOf];
  if (chip.wrongModel) return ['danger', 'Sai model', `Model khác yêu cầu (${chip.wrongModel})`];
  if (!chip.sn && !hasLabelData(chip)) return ['warning', 'Tem trống', 'Chưa có thông tin tem'];
  if (dup) return ['warning', 'Nghi trùng', `Có thể chụp lại tem ${dup.sn}`];
  if (chip.src !== 'manual' && chip.conf < 0.6) return ['warning', 'Cần xem', 'AI chưa chắc – kiểm tra lại'];
  if (chip.seq && !chip.userConfirmed) return ['warning', 'Theo thứ tự chụp', chip.seq];
  if (chip.src === 'manual') return ['neutral', 'Nhập tay', chip.userConfirmed ? 'Bạn đã xác nhận' : 'Nhập tay'];
  return null;
}

function chipHtml(chip) {
  const st = chipStatus(chip);
  const title = labelTitle(chip);
  const meta = [chip.model, chip.ref && `REF ${chip.ref}`, chip.lot && `LOT ${chip.lot}`, chip.year, chip.maker].filter(v => v && v !== title);
  const hint = `${st ? `, ${st[2]}` : ''}. Enter để xem và sửa, Delete để xoá`;
  return `<div class="chip ${st && st[0] !== 'neutral' ? `st-${st[0]}` : ''}" data-id="${chip.id}">
    <button type="button" class="chip-open" data-focus="chip:${chip.id}" title="${esc([chip.product, ...meta, chip.country].filter(Boolean).join(' · '))}">
      ${chip.images?.length
        ? `<span class="chip-thumb-wrap"><img class="chip-thumb" loading="lazy" alt="" src="/files/${chip.images[0]}/thumb">${chip.images.length > 1 ? `<span class="chip-count">×${chip.images.length}</span>` : ''}</span>`
        : `<span class="chip-thumb none" aria-hidden="true">${icon('edit')}</span>`}
      <span class="chip-main">
        <span class="sn">${esc(title || 'Tem trống')}</span>
        ${meta.length ? `<span class="chip-meta">${meta.map(esc).join(' · ')}</span>` : ''}
        ${st ? statusBadgeHtml(st) : ''}
      </span><span class="sr-only">${esc(hint)}</span>
    </button>
    <button type="button" class="chip-del" data-quick-del="${chip.id}" aria-label="Xoá tem ${esc(chip.sn || '')} (có thể hoàn tác)" title="Xoá tem (có thể hoàn tác)">${icon('close')}</button>
  </div>`;
}

const PHOTO_LABEL = { khong_sn: 'Tem không có số series', khong_model: 'Tem không có model / ký mã hiệu', van_chuyen: 'Tem vận chuyển', giay_to: 'Giấy tờ', bao_bi: 'Bao bì / thùng', thiet_bi: 'Toàn cảnh thiết bị', khac: 'Ảnh khác', tem: 'Tem không rõ' };

function fmtSize(bytes) {
  if (!bytes) return '';
  return bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function fmtWhen(sec) {
  if (!sec) return '';
  const d = new Date(sec * 1000);
  return `${pad2(d.getDate())}/${pad2(d.getMonth() + 1)}/${d.getFullYear()} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function imageInfo(img) {
  return [img.filename, img.taken_at ? `chụp ${fmtWhen(img.taken_at)}` : '', fmtSize(img.original_size)].filter(Boolean).join(' · ');
}

function needsReupload(img) {
  return img.status === 'error' || S.cert?.data?.placed?.[img.id] === 'skip';
}

function infoThumb(x, badge, cls = '', note = '') {
  return `<figure class="thumb-wrap">
    <button type="button" class="thumb" data-img="${x.id}" ${x.status === 'error' ? '' : 'data-skip="1"'} title="${esc([imageInfo(x), note].filter(Boolean).join('\n'))}" aria-label="${esc(`${x.filename || 'Ảnh'}: ${note || badge}`)}"><img loading="lazy" alt="" src="/files/${x.id}/thumb"><span class="badge ${cls}">${esc(badge)}</span></button>
    <figcaption>${note ? `<span class="note">${esc(note)}</span>` : ''}<b>${esc(x.filename || '(không tên)')}</b>${x.taken_at ? `<span>${esc(fmtWhen(x.taken_at))}</span>` : ''}</figcaption></figure>`;
}

function photoLabel(img) {
  return PHOTO_LABEL[img.ai?.photo] || 'Không thấy tem';
}

function imageBuckets(g, imgs) {
  const d = S.cert.data;
  const usedFacts = new Set(Object.values(g.facts || {}).flat().filter(hasLabelData).map(f => f.image));
  const b = { used: [], unread: [], notlabel: [], deleted: [], failed: [], pending: [] };
  for (const img of imgs) {
    const p = d.placed[img.id];
    if (img.status === 'pending' || img.status === 'analyzing') b.pending.push(img);
    else if (img.status === 'error') b.failed.push(img);
    else if ((p && p !== 'skip' && d.chips[p]) || usedFacts.has(img.id)) b.used.push(img);
    else if (p === 'skip') b[skipCategory(img)].push(img);
    else b.pending.push(img);
  }
  return b;
}

function imageAudit(g, imgs, b) {
  const d = S.cert.data;
  const rejects = S.rejects[g.id] || [];
  const tray = (g.tray || []).filter((id) => d.chips[id]).length;
  const segs = [
    ['used', 'success', b.used.length, `${b.used.length} ảnh đã dùng`],
    ['unread', 'warning', b.unread.length, `${b.unread.length} ảnh tem cần kiểm tra`],
    ['notlabel', 'neutral', b.notlabel.length, `${b.notlabel.length} ảnh không phải tem`],
    ['deleted', 'subtle', b.deleted.length, `${b.deleted.length} đã bỏ`],
    ['failed', 'danger', b.failed.length, `${b.failed.length} ảnh AI đọc lỗi`],
    ['pending', 'info', b.pending.length, `${b.pending.length} ảnh đang chờ AI`],
  ].filter((s) => s[2]);
  if (!imgs.length) return `<p class="muted small">Chưa có ảnh nào. <a href="#/cert/${S.cert.id}/2">Tải ảnh ở bước 2 ${icon('right')}</a></p>`;
  return `<div class="funnel">
      <div class="stackbar" role="group" aria-label="Phân loại ${imgs.length} ảnh">
        ${segs.map(([k, cls, n, text]) => `<button type="button" class="seg ${cls}" style="flex:${n}" data-jump-seg="${k}" title="${esc(text)}" aria-label="${esc(text)}"></button>`).join('')}
      </div>
      <div class="funnel-text small"><b>${imgs.length} ảnh</b> = ${segs.map(([k, cls, , text]) => `<a href="#" data-jump-seg="${k}"><span class="dot ${cls}" aria-hidden="true"></span>${esc(text)}</a>`).join(' <span class="muted">+</span> ')}
        ${tray ? ` <span class="muted">·</span> <a href="#" data-jump-tray class="warning-text"><b>${tray}</b> tem chưa xếp</a>` : ''}
        ${rejects.length ? ` <span class="muted">·</span> <a href="#" data-jump-seg="rejects" class="danger-text"><b>${rejects.length}</b> file không tải được</a>` : ''}
      </div>
    </div>`;
}

function skipCategory(img) {
  if (S.cert.data.userSkip?.[img.id]) return 'deleted';
  const ai = img.ai || {};
  const labelLike = ai.photo === 'tem' && (ai.model || ai.ref || /^Bỏ SN|không có model/.test(ai.check || ''));
  return ['khong_sn', 'khong_model'].includes(ai.photo) || labelLike || ai.sn ? 'unread' : 'notlabel';
}

const SKIP_GROUPS = [
  ['unread', 'Ảnh tem cần kiểm tra', 'Chỉ nhập những thông tin có trên tem. Có thể để trống SN.'],
  ['notlabel', 'Không phải tem', 'Ảnh toàn cảnh thiết bị, thùng hộp, giấy tờ… không có SN.'],
  ['deleted', 'Đã bỏ', 'Mở ảnh và chọn “Nhập tem” để dùng lại.'],
];

function skipReason(img) {
  if (skipCategory(img) === 'deleted') return 'Đã bỏ';
  return skipCategory(img) === 'unread' ? 'Kiểm tra tem' : photoLabel(img);
}

function perUnitOf(g, key) {
  if (key === 'main') return 1;
  const acc = (g.item?.phu_kien || []).find((a) => a.key === key);
  return Math.max(1, Math.round(Number(acc?.sl_moi_may) || 1));
}

const rowCount = (g, key) => new Set((g.cells[key] || []).flat().map((id) => normSn(S.cert.data.chips[id]?.sn)).filter(Boolean)).size;

function trayReason(g, chip) {
  if (chip.dupOf && S.cert.data.chips[chip.dupOf]) return 'Có thể là ảnh chụp lại của một tem đã có';
  if (chip.wrongModel) return `Model trên tem khác yêu cầu (${chip.wrongModel})`;
  if (!chip.sn) return 'Chưa xác định được dòng cho tem này';
  if (labeledRows(g).some((r) => r.key === chip.kind)) return 'Dòng AI đoán đã đủ tem';
  return 'AI chưa biết của thiết bị nào';
}

const words = (t) => new Set(String(t || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd').split(/[^a-z0-9]+/).filter((w) => w.length >= 3));

function likelyRows(g, chip) {
  const name = words(chip.product);
  const scored = labeledRows(g).map((r) => {
    const want = expectedModel(g, r.key);
    let s = r.key === chip.kind ? 4 : 0;
    if (chip.model && want && normSn(chip.model).length >= 3 && modelLike(chip.model, want)) s += 3;
    const overlap = [...words(r.ten)].filter((w) => name.has(w)).length;
    if (overlap) s += Math.min(2, overlap);
    if (rowCount(g, r.key) < r.need) s += 1;
    return [r, s];
  });
  const top = scored.filter(([, s]) => s > 1).sort((a, b) => b[1] - a[1]).slice(0, 3).map(([r]) => r);
  return top.length ? top : scored.filter(([, s]) => s === 1).slice(0, 2).map(([r]) => r);
}

function targetOptions(g, chip, current) {
  const rows = labeledRows(g);
  const silent = (g.item.phu_kien || []).filter((a) => !a.co_tem && !MAIN_BODY_RE.test(accName(a)));
  return `${rows.map((r) => `<optgroup label="${esc(r.ten)}">${(g.cells[r.key] || []).map((col, u) => {
      const n = new Set(col.filter(id => id !== chip.id).map(id => normSn(S.cert.data.chips[id]?.sn)).filter(Boolean)).size;
      const cap = perUnitOf(g, r.key);
      const v = `${r.key}|${u}`;
      return `<option value="${esc(v)}" ${v === current ? 'selected' : ''}>${esc(r.ten)} · ${esc(g.item.don_vi || 'Máy')} ${u + 1}${n || chip.sn ? ` (${n}/${cap} SN)` : ''}</option>`;
    }).join('')}</optgroup>`).join('')}
    ${silent.length ? `<optgroup label="Thiết bị chưa bật “Có tem”">${silent.map((a) => `<option value="${esc(a.key)}|auto">${esc(accName(a))}</option>`).join('')}</optgroup>` : ''}`;
}

function chipLocation(g, chipId) {
  const key = chipRow(g, chipId);
  return key ? `${key}|${g.cells[key].findIndex((c) => c.includes(chipId))}` : 'tray';
}

function moveChip(g, chipId, value, learn = true) {
  const d = S.cert.data;
  const chip = d.chips[chipId];
  if (!chip || !value) return false;
  g.tray = g.tray.filter((id) => id !== chipId);
  for (const cols of Object.values(g.cells)) for (const col of cols) { const i = col.indexOf(chipId); if (i >= 0) col.splice(i, 1); }
  if (value === 'tray') { g.tray.push(chipId); return true; }
  let [key, unit] = value.split('|');
  const acc = (g.item.phu_kien || []).find((a) => a.key === key);
  if (acc && !acc.co_tem) {
    acc.co_tem = true;
    acc.tem_src = 'user';
    acc.truong ||= [...TEM_FIELDS];
    ensureCells(g);
  }
  if (unit === 'auto') {
    const col = pickColumn(g, key, -1);
    unit = col >= 0 ? col : 0;
  }
  g.cells[key][Number(unit)].push(chipId);
  Object.assign(chip, { kind: key, modelChecked: true, userMoved: true });
  delete chip.seq;
  delete chip.wrongModel;
  delete chip.dupOf;
  if (learn) learnPlacement(g, chip, key);
  return true;
}

function placeChip(g, chipId, value) {
  const snap = snapshotCert();
  if (!moveChip(g, chipId, value)) return;
  save();
  renderReview();
  const loc = chipLocation(g, chipId).split('|');
  const row = labeledRows(g).find((r) => r.key === loc[0]);
  undoable(`Đã xếp tem ${S.cert.data.chips[chipId]?.sn || ''} vào ${row?.ten || ''} · Máy ${Number(loc[1]) + 1}`, snap);
}

async function rereadGroup(g) {
  const d = S.cert.data;
  const imgs = S.images.filter((x) => x.group_id === g.id);
  if (!imgs.length) return toast('Thiết bị này chưa có ảnh', true);
  const readable = imgs.filter((x) => x.has_main !== false);
  const manual = groupChipIds(g).filter((id) => d.chips[id]?.src === 'manual');
  const msg = `<p>${readable.length === imgs.length
    ? `AI sẽ đọc lại ${imgs.length} ảnh và xếp lại bảng từ đầu.`
    : `${imgs.length - readable.length} ảnh đã xoá bản lớn nên chỉ xếp lại theo kết quả cũ; ${readable.length} ảnh còn lại AI sẽ đọc lại.`}</p>
    <p>${manual.length ? `Giữ nguyên ${manual.length} tem bạn đã nhập tay. ` : ''}Có thể hoàn tác ngay sau đó.</p>`;
  if (!await ask('Đọc & xếp lại toàn bộ?', msg, { ok: 'Đọc & xếp lại' })) return;
  const snap = snapshotCert();
  const keep = manual.map((id) => [id, d.chips[id], chipLocation(g, id)]);
  resetGroupChips(g);
  for (const [id, chip, loc] of keep) {
    d.chips[id] = chip;
    for (const imgId of chip.images || []) d.placed[imgId] = id;
    moveChip(g, id, loc);
  }
  await saveNow();
  const res = await retryImages(readable);
  startPolling();
  renderReview();
  const certId = S.cert.id;
  toast(retrySummary(res) || 'Đã xếp lại theo kết quả AI đã đọc', false, {
    label: 'Hoàn tác',
    run: () => {
      if (S.cert?.id !== certId) return;
      Object.assign(S.cert.data, clone(snap));
      // keep the restored layout even when the re-reads finish
      for (const img of S.images.filter((x) => x.group_id === g.id)) if (S.cert.data.placed[img.id]) S.cert.data.placedAt[img.id] = img.attempt || 0;
      save();
      renderReview();
    },
  });
}

function candidateStrip(key, photos) {
  if (!photos.length) return '';
  return `<div class="cands" data-cands="${esc(key)}">
    <div class="cand-list">${photos.map(img => `<button type="button" class="cand-img" data-cand-view="${esc(img.id)}"
      title="${esc(img.filename)}" aria-label="Kiểm tra ${esc(img.filename)}">
      <img loading="lazy" alt="" src="/files/${esc(img.id)}/thumb"></button>`).join('')}</div>
  </div>`;
}

function snBadge(count, need, issue = false) {
  const label = count < need ? ['warning', `Thiếu ${need - count} SN`] : count > need ? ['danger', `Thừa ${count - need} SN`]
    : issue ? ['warning', 'Cần xem'] : ['success', 'Đủ SN'];
  return statusBadgeHtml([label[0], `${label[1]} · ${count}/${need}`], 'data-pill');
}

function labelBadge(seen, issue = false) {
  return statusBadgeHtml(!seen ? ['warning', 'Chưa thấy tem'] : issue ? ['warning', 'Cần xem'] : ['success', 'Đã có tem'], 'data-pill');
}

function reviewLine(g, row, suggestion) {
  const { key, ten, need } = row;
  const labeled = need != null;
  const state = labeled && labelState(g, row, S.cert.data.chips);
  const candidates = rowCandidates(g, key);
  const enough = state.done;
  const cols = g.cells[key] || [];
  const unitName = g.item.don_vi || 'Máy';
  return `<tr class="${!labeled || enough ? 'done' : 'open'}" data-key="${esc(key)}">
    <td>
      <div class="print-line">
        <div data-output>${esc(ten)}</div>
        <b data-qty></b>
      </div>
      <div class="review-tools">
        <div class="row tight">
          ${labeled ? (state.serialized ? snBadge(state.count, need) : labelBadge(enough)) : ''}
          <button type="button" class="link-btn" data-row-edit="${esc(key)}">Sửa dòng</button>
          ${labeled ? `<button type="button" class="link-btn" data-add="${esc(key)}">${icon('plus')} Nhập tem</button>` : ''}
        </div>
        <div data-checks="${esc(key)}"></div>
        ${suggestion ? `<div class="row tight"><span>Ghi thông tin tem cho dòng này?</span>
          <button type="button" class="small ghost" data-tem-yes="${esc(key)}">Ghi tem</button>
          <button type="button" class="small ghost" data-tem-no="${esc(key)}">Không ghi</button></div>` : ''}
        ${labeled || candidates.length ? `<details class="evidence" id="evidence-${esc(g.id)}-${esc(key)}">
          <summary>Đối chiếu tem${candidates.length ? ` · ${candidates.length} ảnh` : ''}</summary>
          ${candidateStrip(key, candidates)}
          ${cols.length ? `<div class="unit-grid">${cols.map((col, u) => {
            const chips = col.map(id => S.cert.data.chips[id]).filter(Boolean);
            const name = `${unitName} ${u + 1}`;
            return `<div class="unit-slot">
              <div class="row spread"><b>${esc(name)}</b>
                <button type="button" class="link-btn" data-add="${esc(key)}" data-slot="${u}" aria-label="Nhập tem cho ${esc(name)}">${icon('plus')} Tem</button></div>
              <div class="cell ${chips.length ? '' : 'empty'}" role="group" data-row="${esc(key)}" data-unit="${u}"
                aria-label="${esc(ten)} · ${esc(name)}">${chips.map(chipHtml).join('')}</div>
            </div>`;
          }).join('')}</div>` : ''}
        </details>` : ''}
      </div>
    </td></tr>`;
}

function reviewCard(g, i) {
  if (!g.item) return `<div class="card"><h2>Thiết bị ${pad2(i + 1)}</h2><div class="muted">Chưa chọn model.</div></div>`;
  ensureCells(g);
  const d = S.cert.data;
  const labeled = new Map(labeledRows(g).map(row => [row.key, row]));
  const rows = [labeled.get('main'), ...(g.item.phu_kien || []).map(a => labeled.get(a.key) || { key: a.key, ten: accName(a) })];
  const imgs = S.images.filter((x) => x.group_id === g.id);
  const b = imageBuckets(g, imgs);
  const skipped = [...b.unread, ...b.notlabel, ...b.deleted];
  const trayChips = g.tray.map((id) => d.chips[id]).filter(Boolean);
  const accs = (g.item.phu_kien || []).filter((a) => !MAIN_BODY_RE.test(accName(a)));
  const temOn = accs.filter((a) => a.co_tem).length + 1;
  const filter = (S.reviewFilter ||= {})[g.id] || 'all';
  const suggest = new Set(temSuggestions(g).map(s => s.acc.key));
  const rejects = S.rejects[g.id] || [];
  const unitName = g.item.don_vi || 'máy';
  return `
    <section class="review" data-review="${g.id}" aria-labelledby="rv-${g.id}">
      <div class="card-head">
        <h2 id="rv-${g.id}">Mục ${pad2(i + 1)} · ${esc(g.item.ten_hang)} <span class="muted">· ${g.units} ${esc(unitName)}</span></h2>
        <div class="menu">
          <button type="button" class="icon-btn" data-menu aria-haspopup="true" aria-expanded="false" aria-label="Thao tác khác">${icon('more')}</button>
          <div class="menu-pop" role="menu" hidden><button type="button" role="menuitem" data-act="reread">${icon('refresh')} Đọc & xếp lại toàn bộ…</button></div>
        </div>
      </div>
      <div class="matrix-toolbar">
        <div class="segmented" role="group" aria-label="Lọc dòng">
          <button type="button" class="${filter === 'all' ? 'on' : ''}" aria-pressed="${filter === 'all'}" data-filter="all">Tất cả <span class="count">${rows.length}</span></button>
          <button type="button" class="${filter === 'issues' ? 'on' : ''}" aria-pressed="${filter === 'issues'}" data-filter="issues">Cần kiểm tra <span class="count"></span></button>
        </div>
        ${trayChips.length ? `<button type="button" class="link-btn warning-text" data-jump-tray>${trayChips.length} tem chưa xếp ${icon('down')}</button>` : ''}
        <details class="tem-map">
          <summary>Chọn dòng có tem (${temOn}/${accs.length + 1})</summary>
          <div class="tem-list">
            ${accs.length ? '<label class="tem-item tem-all"><input type="checkbox" data-tem-all aria-label="Tất cả thiết bị đi kèm"> Tất cả</label>' : ''}
            <span class="tem-item on"><b>Máy chính</b></span>
            ${accs.map((a) => `<label class="tem-item ${a.co_tem ? 'on' : ''}">
              <input type="checkbox" data-tem="${esc(a.key)}" ${a.co_tem ? 'checked' : ''}> ${esc(accName(a))}</label>`).join('')}
          </div>
        </details>
      </div>
      <div class="matrix-wrap" tabindex="-1"><table class="matrix ${filter === 'issues' ? 'only-issues' : ''}">
        <thead><tr><th scope="col"><div class="print-line"><span>Tên hàng, chủng loại</span><span>Số lượng</span></div></th></tr></thead>
        <tbody>${rows.map(r => reviewLine(g, r, suggest.has(r.key))).join('')}</tbody>
      </table></div>
      <div class="all-done">${icon('check')} Không còn dòng nào cần xử lý. <button type="button" class="link-btn" data-filter="all">Xem tất cả các dòng</button></div>

      <details class="photo-audit" id="audit-${g.id}"><summary>Thống kê ${imgs.length} ảnh</summary>${imageAudit(g, imgs, b)}</details>
      ${trayChips.length ? `<section class="todo" data-tray-section aria-labelledby="tray-${g.id}">
        <div class="row spread">
          <h3 id="tray-${g.id}">${icon('alert')} Tem chưa xếp <span class="count-badge">${trayChips.length}</span></h3>
          ${pickBar()}
          ${trayChips.some((c) => c.wrongModel) ? `<button type="button" class="ghost small" data-act="del-wrong">Xoá ${trayChips.filter((c) => c.wrongModel).length} tem sai model</button>` : ''}
        </div>
        <p class="small muted">Chọn dòng cho từng tem. Tem chưa xếp không có trong chứng thư.</p>
        <div class="tray" data-tray="1">${trayChips.map((c) => trayCard(g, c)).join('')}</div>
      </section>` : '<div class="tray empty-tray" data-tray="none"></div>'}

      ${b.failed.length ? `<section class="sub-section" data-failed><h3 class="danger-text">${icon('alert')} Ảnh AI chưa đọc được (${b.failed.length})</h3>
        <button type="button" class="small ghost" data-act="retry-failed">Đọc lại ${b.failed.length} ảnh lỗi</button>
        <div class="thumbs info">${b.failed.map((x) => infoThumb(x, 'Lỗi', 'danger', x.error || '')).join('')}</div></section>` : ''}
      ${rejects.length ? `<details class="sub-section" data-rejects><summary><b class="danger-text">${icon('alert')} ${rejects.length} file không tải được</b></summary>
        <ul class="small">${rejects.map((r) => `<li><b>${esc(r.name)}</b> – ${esc(r.reason)}</li>`).join('')}</ul></details>` : ''}
      ${skipped.length ? `<section class="skipped">
        <h3>Ảnh chưa dùng (${skipped.length})</h3>
        ${SKIP_GROUPS.map(([k, title, hint]) => {
          const list = b[k];
          return list.length ? `<details data-skip-group="${k}">
            <summary><b>${title}</b> <span class="muted">(${list.length})</span></summary>
            <p class="muted small">${hint}</p>
            ${k === 'unread'
              ? Object.entries(list.reduce((m, x) => {
                const name = (kindOf(x) && kindOf(x) !== 'none' && kindOf(x) !== 'other' && kindName(g, kindOf(x))) || x.ai?.product || 'Chưa rõ thiết bị';
                (m[name] ||= []).push(x);
                return m;
              }, {})).sort((a, c) => c[1].length - a[1].length).map(([name, xs]) => `
                <div class="skip-sub"><b>${esc(name)}</b> <span class="muted">(${xs.length} ảnh)</span></div>
                <div class="thumbs info">${xs.map((x) => infoThumb(x, 'Xem tem', 'warning', skipReason(x))).join('')}</div>`).join('')
              : `<div class="thumbs info">${list.map((x) => infoThumb(x, k === 'deleted' ? 'Đã bỏ' : '–', 'neutral', k === 'deleted' ? '' : photoLabel(x))).join('')}</div>`}
          </details>` : '';
        }).join('')}
      </section>` : ''}
    </section>`;
}

function trayCard(g, chip) {
  const likely = likelyRows(g, chip);
  const guess = chip.product || kindLabel(chip);
  return `<div class="tray-card">
    <label class="pick-wrap">${pickBox(`tray:${g.id}`, chip.id, `Chọn tem ${labelTitle(chip)}`)}</label>
    ${chipHtml(chip)}
    <div class="q">
      <b>Tem này của thiết bị nào?</b>
      <div class="q-btns">${likely.map((r) => `<button type="button" class="ghost q-btn" data-place-row="${esc(r.key)}" data-chip="${chip.id}">${esc(r.ten)}</button>`).join('')}</div>
      <label class="sr-only" for="pl-${chip.id}">Chọn dòng khác cho tem ${esc(chip.sn || '')}</label>
      <select class="place" id="pl-${chip.id}" data-place="${chip.id}"><option value="">Dòng khác…</option>${targetOptions(g, chip, '')}</select>
      <details class="plain"><summary class="small">${icon('info')} Chi tiết</summary><div class="small muted">
        ${esc(trayReason(g, chip))}.${guess ? ` AI đoán: ${esc(guess)}${chip.match ? ` (${esc(MATCH_LABEL[chip.match] || '')})` : ''}.` : ''}
        ${chip.check ? `<br>${esc(chip.check)}` : ''}</div></details>
    </div>
  </div>`;
}

function bindReview(g) {
  const card = $(`[data-review="${g.id}"]`);
  if (!card) return;
  const d = S.cert.data;
  bindMenus(card);
  if (window.Sortable) {
    const attach = (el) => Sortable.create(el, {
      group: `chips-${g.id}`,
      filter: 'select, .chip-del, .q, summary, .pick-wrap',
      preventOnFilter: false,
      // chips are <button>s, which never start a native HTML5 drag
      forceFallback: true,
      fallbackTolerance: 5,
      animation: matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 150,
      ghostClass: 'sortable-ghost',
      chosenClass: 'sortable-chosen',
      onStart: () => { dragging = true; card.classList.add('dragging'); },
      onEnd: () => { dragging = false; card.classList.remove('dragging'); readMatrix(g, card); },
    });
    $$('.tray', card).forEach(attach);
    $$('.evidence', card).forEach((box) => {
      const init = () => {
        if (!box.open) return;
        box.removeEventListener('toggle', init);
        $$('.cell', box).forEach(attach);
      };
      box.addEventListener('toggle', init);
      init();
    });
  }
  $$('.chip', card).forEach((el) => {
    const chip = d.chips[el.dataset.id];
    $('.chip-open', el).addEventListener('click', () => chipDialog(g, chip));
    $('.chip-open', el).addEventListener('keydown', (e) => {
      if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); quickDeleteChip(g, chip.id); }
    });
    $('[data-quick-del]', el).addEventListener('click', () => quickDeleteChip(g, chip.id));
  });
  $$('[data-place]', card).forEach((sel) => sel.addEventListener('change', () => placeChip(g, sel.dataset.place, sel.value)));
  $$('[data-place-row]', card).forEach((b) => b.addEventListener('click', () => placeChip(g, b.dataset.chip, `${b.dataset.placeRow}|auto`)));
  $$('[data-tem-yes]', card).forEach((b) => b.addEventListener('click', () => answerTem(g, b.dataset.temYes, true)));
  $$('[data-tem-no]', card).forEach((b) => b.addEventListener('click', () => answerTem(g, b.dataset.temNo, false)));
  const jump = (el) => { if (!el) return; if (el.tagName === 'DETAILS') el.open = true; el.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  $$('[data-jump-seg]', card).forEach((a) => a.addEventListener('click', (e) => {
    e.preventDefault();
    const k = a.dataset.jumpSeg;
    if (k === 'used') {
      (S.reviewFilter ||= {})[g.id] = 'all';
      $('[data-filter="all"]', card).click();
      return jump($('.matrix-wrap', card));
    }
    jump(k === 'failed' ? $('[data-failed]', card) : k === 'rejects' ? $('[data-rejects]', card) : k === 'pending' ? $('.matrix-wrap', card) : $(`[data-skip-group="${k}"]`, card));
  }));
  $$('[data-jump-tray]', card).forEach(b => b.addEventListener('click', (e) => { e.preventDefault(); jump($('[data-tray-section]', card)); }));
  $$('[data-filter]', card).forEach((b) => b.addEventListener('click', () => {
    (S.reviewFilter ||= {})[g.id] = b.dataset.filter;
    $('.matrix', card).classList.toggle('only-issues', b.dataset.filter === 'issues');
    $$('.segmented [data-filter]', card).forEach((x) => { x.classList.toggle('on', x.dataset.filter === b.dataset.filter); x.setAttribute('aria-pressed', String(x.dataset.filter === b.dataset.filter)); });
    updateReviewProgress(card);
  }));
  $$('[data-tem]', card).forEach((b) => b.addEventListener('change', () => {
    const acc = g.item.phu_kien.find((a) => a.key === b.dataset.tem);
    if (!acc) return;
    acc.co_tem = !acc.co_tem;
    acc.tem_src = 'user';
    delete acc.autoTem;
    delete acc.temNo;
    if (acc.co_tem) acc.truong ||= [...TEM_FIELDS];
    ensureCells(g);
    save();
    renderReview();
    $(`[data-review="${g.id}"] .tem-map`).open = true;
    $(`[data-review="${g.id}"] [data-tem="${CSS.escape(acc.key)}"]`)?.focus();
  }));
  pickTemMap(g, card);
  pickTray(g, card);
  $('[data-act="reread"]', card)?.addEventListener('click', () => rereadGroup(g));
  $('[data-act="retry-failed"]', card)?.addEventListener('click', async (e) => {
    const res = await withBusy(e.currentTarget, 'Đang gửi…', () => retryImages(S.images.filter((x) => x.group_id === g.id && x.status === 'error')));
    toast(retrySummary(res), !!res.failed);
    startPolling();
  });
  $('[data-act="del-wrong"]', card)?.addEventListener('click', () => {
    const ids = g.tray.filter((id) => d.chips[id]?.wrongModel);
    const snap = snapshotCert();
    for (const id of ids) quickDeleteChip(g, id, true);
    save();
    renderReview();
    undoable(`Đã xoá ${ids.length} tem sai model (ảnh chuyển xuống “Đã bỏ”)`, snap);
  });
  updateReviewProgress(card);
  $$('[data-row-edit]', card).forEach((b) => b.addEventListener('click', () => rowDialog(g, b.dataset.rowEdit, renderReview)));
  $$('[data-add]', card).forEach((b) => b.addEventListener('click', () => {
    const key = b.dataset.add;
    const chip = { id: uid('c'), sn: '', model: '', year: '', maker: '', country: '', images: [], conf: 1, src: 'manual', kind: key };
    const cols = g.cells[key];
    const empty = b.dataset.slot != null ? Number(b.dataset.slot) : cols.findIndex((c) => c.filter((id) => d.chips[id]).length < perUnitOf(g, key));
    chipDialog(g, chip, null, `${key}|${empty >= 0 ? empty : 0}`);
  }));
  $$('[data-cands]', card).forEach((tr) => {
    $$('[data-cand-view]', tr).forEach((b) => b.addEventListener('click', () => skippedDialog(g, S.images.find((x) => x.id === b.dataset.candView), tr.dataset.cands)));
  });
  $$('[data-img]', card).forEach((t) => t.addEventListener('click', () => {
    const img = S.images.find((x) => x.id === t.dataset.img);
    if (!t.dataset.skip) return imageDialog(img);
    skippedDialog(g, img);
  }));
}

function bestRowFor(g, img) {
  const ai = img.ai || {};
  const rows = labeledRows(g);
  return rows.find((r) => r.key === ai.kind)?.key
    || rows.find((r) => { const w = expectedModel(g, r.key); return w && ai.model && normSn(ai.model).length >= 4 && modelLike(ai.model, w); })?.key
    || rows.find((r) => rowCount(g, r.key) < r.need)?.key || 'main';
}

function newChipFromImages(g, imgs, key = bestRowFor(g, imgs[0])) {
  const ai = imgs[0].ai || {};
  const proof = proofOf(imgs[0]);
  const chip = {
    id: uid('c'), sn: candNum(imgs[0]), model: ai.model || '', year: ai.year || '', maker: ai.maker || '',
    country: ai.country || '', ref: proof?.ref || '', lot: proof?.lot || '', product: ai.product || '', images: imgs.map((x) => x.id), conf: 1, src: 'manual', kind: key, userConfirmed: true,
  };
  const col = pickColumn(g, key, -1);
  chipDialog(g, chip, null, `${key}|${col >= 0 ? col : 0}`);
}

function skippedDialog(g, img, key = null) {
  if (!img) return;
  const cat = skipCategory(img);
  const proof = proofOf(img);
  const codes = [proof?.ref && `REF: ${proof.ref}`, proof?.lot && `LOT: ${proof.lot}`].filter(Boolean);
  const body = dialog(`
    <h2>${cat === 'deleted' ? 'Tem đã bỏ' : 'Kiểm tra ảnh tem'}</h2>
    <div class="muted small file-info">${esc(imageInfo(img))}</div>
    ${codes.length ? `<p class="mono">${esc(codes.join(' · '))}</p>` : ''}
    <img class="preview-img" src="/files/${img.id}/main" alt="Ảnh ${esc(img.filename || '')}">
    <div class="row spread dlg-actions">
      <span class="muted small">Chỉ nhập SN nếu thấy ký hiệu số sê-ri trên tem.</span>
      <div class="row"><button type="button" class="ghost" data-close>Đóng</button><button type="button" data-act="make">Nhập tem…</button></div>
    </div>`, 'wide');
  $('[data-act="make"]', body).addEventListener('click', () => newChipFromImages(g, [img], g.cells[key] ? key : bestRowFor(g, img)));
}

function quickDeleteChip(g, chipId, silent = false) {
  const d = S.cert.data;
  const chip = d.chips[chipId];
  if (!chip) return;
  const snap = silent ? null : snapshotCert();
  for (const imgId of chip.images) { d.placed[imgId] = 'skip'; (d.userSkip ||= {})[imgId] = true; }
  removeChip(g, chipId);
  if (silent) return;
  save();
  renderReview();
  undoable(`Đã xoá tem ${labelTitle(chip)}`, snap);
}

function readMatrix(g, card) {
  const before = groupChipIds(g);
  const rowBefore = Object.fromEntries(before.map((id) => [id, chipRow(g, id)]));
  for (const el of $$('.cell', card)) {
    const ids = $$('.chip', el).map((c) => c.dataset.id);
    g.cells[el.dataset.row][Number(el.dataset.unit)] = ids;
    for (const id of ids) {
      const chip = S.cert.data.chips[id];
      if (!chip) continue;
      chip.modelChecked = true;
      delete chip.wrongModel;
      if (rowBefore[id] !== el.dataset.row) {
        chip.kind = el.dataset.row;
        chip.userMoved = true;
        learnPlacement(g, chip, el.dataset.row);
      }
    }
  }
  g.tray = $$('.tray .chip', card).map((c) => c.dataset.id);
  const now = new Set(groupChipIds(g));
  for (const id of before) if (!now.has(id) && S.cert.data.chips[id]) g.tray.push(id);
  save();
  renderReview();
}

function chipDialog(g, chip, onSave, target = null, audit = null) {
  if (!chip) return;
  const d = S.cert.data;
  let shown = audit?.image || chip.images[0];
  const inGroup = !!d.chips[chip.id];
  const where = inGroup ? chipLocation(g, chip.id) : 'tray';
  const selected = target || where;
  const mergeTargets = inGroup && !audit
    ? groupChipIds(g).map((id) => d.chips[id]).filter((c) => c && c.id !== chip.id && c.sn)
      .sort((a, b) => (b.id === chip.dupOf) - (a.id === chip.dupOf))
    : [];
  const st = chipStatus(chip);
  const body = dialog(`
    <h2>${inGroup ? `Tem ${esc(labelTitle(chip))}` : 'Thêm tem'}</h2>
    ${audit ? `<div class="astra-note small"><b>${esc(audit.summary)}</b><br>${esc(audit.detail)}</div>` : ''}
    <div class="small muted">
      ${chip.src === 'manual' ? (chip.userConfirmed ? 'Bạn nhập / xác nhận' : 'Nhập tay') : `AI đọc từ tem · độ tin cậy ${Math.round((chip.conf || 0) * 100)}%`}
      ${chip.product ? ` · Thiết bị: <b>${esc(chip.product)}</b>` : ''} ${st && st[0] !== 'neutral' ? statusBadgeHtml([st[0], st[1]]) : ''}
    </div>
    <div class="dlg-split">
      <div>${chip.images.length ? `<img class="preview-img" id="chip-img" src="/files/${shown}/main" alt="Ảnh tem ${esc(chip.sn || '')}">
        <div class="small muted file-info" id="chip-file"></div>
        ${chip.images.length > 1 ? `<div class="thumbs mini">${chip.images.map((id, i) => `<button type="button" class="thumb" data-pick="${id}" aria-label="Ảnh ${i + 1}"><img alt="" src="/files/${id}/thumb"></button>`).join('')}</div>` : ''}`
        : '<div class="muted no-img">Tem nhập tay, không có ảnh.</div>'}</div>
      <div class="dlg-form">
        <label class="field"><span>SN (nếu có)</span><input name="sn" class="mono" value="${esc(chip.sn)}" autofocus></label>
        <label class="field"><span>Chuyển tới…</span><select name="move"><option value="tray" ${selected === 'tray' ? 'selected' : ''}>Tem chưa xếp</option>${targetOptions(g, chip, selected)}</select></label>
        <div class="grid two-col">
          <label class="field"><span>Model</span><input name="model" value="${esc(chip.model)}"></label>
          <label class="field"><span>REF</span><input name="ref" class="mono" value="${esc(chip.ref || '')}"></label>
          <label class="field"><span>LOT</span><input name="lot" class="mono" value="${esc(chip.lot || '')}"></label>
          <label class="field"><span>Năm sản xuất</span><input name="year" value="${esc(chip.year)}"></label>
          <label class="field"><span>Nước sản xuất</span><input name="country" value="${esc(chip.country)}"></label>
        </div>
        <label class="field"><span>Hãng</span><input name="maker" value="${esc(chip.maker)}"></label>
        <p class="muted small">Mỗi trường chỉ nhập một mã trên tem này. Không có thì để trống. Nếu tem khác trùng một mã, vẫn nhập riêng.</p>
        ${chip.check ? `<details class="plain"><summary class="small">${icon('info')} Chi tiết kỹ thuật</summary><div class="small muted">${esc(chip.check)}</div></details>` : ''}
      </div>
    </div>
    ${mergeTargets.length ? `<div class="decide">
      <b>Ảnh này chụp trùng một tem khác?</b> Gộp vào tem đó (ảnh được giữ, tem này bị bỏ):
      <div class="row tight">
        <label class="sr-only" for="merge-into">Gộp vào tem</label>
        <select name="merge-into" id="merge-into">${mergeTargets.map((c) => `<option value="${c.id}" ${c.id === chip.dupOf ? 'selected' : ''}>SN ${esc(c.sn)}${c.model ? ` · ${esc(c.model)}` : ''}${c.id === chip.dupOf ? ' (nghi trùng)' : ''}</option>`).join('')}</select>
        <button type="button" class="small ghost" data-act="merge">Gộp</button>
        ${chip.dupOf ? '<button type="button" class="ghost small" data-act="not-dup">Không trùng, là tem khác</button>' : ''}
      </div></div>` : ''}
    <div class="row spread dlg-actions">
      ${inGroup && !audit ? '<button type="button" class="danger" data-act="del">Xoá tem</button>' : '<span></span>'}
      <div class="row"><button type="button" class="ghost" data-close>Huỷ</button><button type="button" data-act="ok">${audit ? 'Xác nhận và lưu' : 'Lưu'}</button></div>
    </div>`, 'wide');
  const showFile = () => {
    const img = S.images.find(i => i.id === shown);
    if (img) $('#chip-file', body).textContent = imageInfo(img);
  };
  showFile();
  $$('[data-pick]', body).forEach((t) => t.addEventListener('click', () => {
    shown = t.dataset.pick;
    $('#chip-img').src = `/files/${shown}/main`;
    showFile();
  }));
  $('[name="sn"]', body).addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); $('[data-act="ok"]', body).click(); } });
  $('[data-act="ok"]', body).addEventListener('click', async (event) => {
    const fields = ['sn', 'model', 'ref', 'lot', 'year', 'maker', 'country'];
    if (audit) {
      const { review } = audit;
      const button = event.currentTarget;
      button.disabled = true;
      const fresh = await api('/api/astra/status', { method: 'POST', json: { cert_id: review.cert.id, step: 3 } }).catch(() => null);
      button.disabled = false;
      if (!button.isConnected || !$('#dialog').open) return;
      if (review.cert !== S.cert || S.step !== 3 || S.reviewEpoch !== review.epoch ||
          fresh?.revision !== review.revision || !fresh.findings?.some(f => f.image === audit.image)) {
        return toast('Đề xuất đã cũ hoặc mất kết nối. Đóng và kiểm tra lại.', true);
      }
      if (!inGroup && $('[name="move"]', body).value === 'tray') return toast('Chọn dòng thiết bị trước khi lưu.', true);
    }
    if (!fields.some(f => $(`[name="${f}"]`, body).value.trim())) return toast('Nhập ít nhất một thông tin trên tem.', true);
    if (['ref', 'lot', 'sn'].some(f => /[;,]/.test($(`[name="${f}"]`, body).value))) {
      return toast('Mỗi tem chỉ ghi một mã cho từng trường. Bấm “Nhập tem” để thêm tem khác.', true);
    }
    const snap = snapshotCert();
    for (const f of fields) chip[f] = $(`[name="${f}"]`, body).value.trim();
    chip.sn = chip.sn.replace(/\s+/g, '');
    chip.conf = 1;
    chip.userConfirmed = true;
    if (!inGroup) {
      d.chips[chip.id] = chip;
      for (const imgId of chip.images) {
        d.placed[imgId] = chip.id;
        const img = S.images.find((x) => x.id === imgId);
        (d.placedAt ||= {})[imgId] = img?.attempt || 0;
        delete d.userSkip?.[imgId];
      }
    }
    onSave?.();
    const move = $('[name="move"]', body).value;
    if (!inGroup || move !== where) moveChip(g, chip.id, move, !audit);
    save();
    if (!audit) trainCollect(trainPairs([chip]), true).catch(() => {});
    closeDialog();
    renderReview();
    if (audit || !inGroup || move !== where) undoable(`${!inGroup ? 'Đã thêm' : move === where ? 'Đã sửa' : 'Đã chuyển'} tem ${labelTitle(chip)}`, snap);
  });
  $('[data-act="merge"]', body)?.addEventListener('click', () => {
    const snap = snapshotCert();
    mergeChip(g, chip.id, $('[name="merge-into"]', body).value);
    save();
    closeDialog();
    renderReview();
    undoable('Đã gộp hai tem', snap);
  });
  $('[data-act="not-dup"]', body)?.addEventListener('click', () => {
    delete chip.dupOf;
    save();
    closeDialog();
    renderReview();
  });
  $('[data-act="del"]', body)?.addEventListener('click', () => {
    closeDialog();
    quickDeleteChip(g, chip.id);
  });
}

const MAIN_MUC = [
  { f: 'model', label: 'Mã sản phẩm' }, { f: 'ky_ma_hieu', label: 'Ký mã hiệu' }, { f: 'ref', label: 'REF' }, { f: 'lot', label: 'LOT' }, { f: 'sn', label: 'SN' },
  { f: 'year', label: 'Năm sản xuất' }, { f: 'maker', label: 'Hãng sản xuất' },
  { f: 'chu_so_huu', label: 'Hãng, nước chủ sở hữu' }, { f: 'country', label: 'Nước sản xuất' },
];
const ACC_MUC = [
  { f: 'ky_ma_hieu', label: 'Ký mã hiệu' }, { f: 'model', label: 'Model' }, { f: 'ref', label: 'REF' }, { f: 'lot', label: 'LOT' }, { f: 'sn', label: 'SN' },
  { f: 'year', label: 'Năm sản xuất' }, { f: 'maker', label: 'Hãng' }, { f: 'country', label: 'Nước sản xuất' },
];
const MUC_SOURCE = {
  model: 'Model', ky_ma_hieu: 'Ký mã hiệu', ref: 'REF', lot: 'LOT', sn: 'danh sách SN', year: 'Năm sản xuất',
  maker: 'Hãng sản xuất', chu_so_huu: 'Hãng, nước chủ sở hữu', country: 'Nước sản xuất',
};

function rowSns(g, key) {
  ensureCells(g);
  const serials = new Map();
  for (const id of (g.cells[key] || []).flat()) {
    const sn = S.cert.data.chips[id]?.sn;
    if (sn && !serials.has(normSn(sn))) serials.set(normSn(sn), sn);
  }
  return [...serials.values()];
}

function setRowSns(g, key, list) {
  const d = S.cert.data;
  ensureCells(g);
  const cols = g.cells[key];
  if (!cols?.length) return;
  const acc = g.item.phu_kien.find((a) => a.key === key);
  const perUnit = key === 'main' ? 1 : Math.max(1, Math.round(Number(acc?.sl_moi_may) || 1));
  // Move whole branches with their serial. Never relabel a photo by list position.
  const branches = new Map();
  for (const id of cols.flat()) {
    const sn = normSn(d.chips[id]?.sn);
    if (!sn) continue;
    if (!branches.has(sn)) branches.set(sn, []);
    branches.get(sn).push(id);
  }
  const next = cols.map(ids => ids.filter(id => d.chips[id] && !d.chips[id].sn));
  [...new Map(list.map(sn => [normSn(sn), sn])).values()].forEach((sn, i) => {
    const col = next[Math.min(Math.floor(i / perUnit), cols.length - 1)];
    const ids = branches.get(normSn(sn));
    if (ids) {
      col.push(...ids);
      branches.delete(normSn(sn));
    } else {
      const id = uid('c');
      d.chips[id] = { id, sn, model: '', year: '', maker: '', country: '', images: [], conf: 1, src: 'manual', kind: key };
      col.push(id);
    }
  });
  for (const ids of branches.values()) for (const id of ids) {
    const c = d.chips[id];
    if (c.images?.length || c.ref || c.lot || c.year || c.model) g.tray.push(id);
    else delete d.chips[id];
  }
  g.cells[key] = next;
}

function rowDialog(g, key, after = fillReviewChecks, onCancel = null) {
  const main = key === 'main';
  const acc = main ? null : g.item.phu_kien.find((a) => a.key === key);
  if (!main && !acc) return;
  const ov = (g.overrides[key] ||= {});
  const unitName = g.item.don_vi || 'máy';
  const base = main
    ? { model: g.item.model, maker: g.item.hang_sx, country: g.item.nuoc_sx }
    : { model: acc.model, maker: acc.hang, country: acc.nuoc };
  const labeled = main || acc.co_tem;
  const snText = labeled ? rowSns(g, key).join('; ') : '';
  const f = (name, label, value, attrs = '') =>
    `<label class="field"><span>${esc(label)}</span><input name="${name}" value="${esc(value ?? '')}" ${attrs}></label>`;
  const body = dialog(`
    <h2>Sửa dòng · ${esc(main ? `Máy chính ${g.item.ten_hang || ''}` : accName(acc))}</h2>
    <div class="grid">
      ${main
        ? f('ten_hang', 'Tên hàng', g.item.ten_hang) + f('mo_ta', 'Mô tả (trong ngoặc)', g.item.mo_ta)
          + f('chu_so_huu', 'Hãng, nước chủ sở hữu', g.item.chu_so_huu)
          + f('tieu_de_pk', 'Tiêu đề phần đi kèm', g.item.tieu_de_pk, 'placeholder="Cung cấp bao gồm:"')
          + f('units', `Số lượng (${unitName})`, g.units, 'type="number" min="1" step="1"') + f('don_vi', 'Đơn vị tính', g.item.don_vi)
        : f('ten', 'Tên thiết bị', acc.ten) + f('ghi_chu', 'Ghi chú (trong ngoặc)', acc.ghi_chu)
          + f('sl_moi_may', `Số lượng / 1 ${unitName} (tổng = ${g.units} × số này)`, acc.sl_moi_may, 'type="number" min="0" step="any"')
          + f('don_vi', 'Đơn vị tính', acc.don_vi)}
      ${f('model', 'Model', ov.model, `placeholder="${esc(base.model || '')}"`)}
      ${f('ky_ma_hieu', 'Ký mã hiệu', main ? g.item.ky_ma_hieu : acc.ky_ma_hieu)}
      ${['ref', 'lot'].map((k) => f(k, `${k.toUpperCase()} (để trống = lấy từ tem nếu có)`, (main ? g.item : acc)[k], `class="mono" placeholder="${esc([...new Set((g.cells[key] || []).flat().map((id) => S.cert.data.chips[id]?.[k]).filter(Boolean))].join('; '))}"`)).join('')}
      ${snNote(main ? g.item : acc, g)}
      ${f('maker', 'Hãng sản xuất', ov.maker, `placeholder="${esc(base.maker || '')}"`)}
      ${f('country', 'Nước sản xuất', ov.country, `placeholder="${esc(base.country || '')}"`)}
      ${f('year', 'Năm sản xuất (điền vào = ghi đè năm đọc từ tem)', ov.year, `placeholder="${esc([...new Set((g.cells[key] || []).flat().map((id) => S.cert.data.chips[id]?.year).filter(Boolean))].join('; ') || 'tem không có năm')}"`)}
    </div>
    <div class="muted small">Để trống để dùng thông tin hồ sơ. Nếu tem khác, bạn có thể chọn giá trị ngay dưới dòng đó.</div>
    <div class="muc-box">
      <div class="row spread"><b>Các mục ghi trong chứng thư</b>
        <span class="row" style="gap:4px"><button type="button" class="ghost small" data-muc="add">${icon('plus')} Thêm mục</button><button type="button" class="ghost small" data-muc="reset">${icon('refresh')} Mặc định</button></span></div>
      <div class="muted small">Sửa tên mục, xoá mục, đổi thứ tự hoặc thêm mục tự nhập. Mục trống giá trị sẽ không in ra.</div>
      <div data-muc-list></div>
    </div>
    <label class="field"><span>SN (cách nhau bằng dấu chấm phẩy, theo thứ tự Máy 1, Máy 2…)${main ? '' : ' – chỉ ghi vào chứng thư khi tick “Có tem”'}</span><textarea name="sns" rows="3">${esc(snText)}</textarea></label>
    ${main ? '' : `
      <label class="field"><span>Dòng bổ sung bên dưới tên (mỗi dòng một ý)</span><textarea name="dong_them" rows="2">${esc((acc.dong_them || []).join('\n'))}</textarea></label>
      <label class="check"><input type="checkbox" name="co_tem" ${acc.co_tem ? 'checked' : ''}> Có tem: ghi thông tin trên tem, kể cả khi không có SN</label>`}
    <label class="check"><input type="checkbox" name="keep_doc" ${ov.keep_doc ? 'checked' : ''}> Giữ theo file yêu cầu cho cả dòng (không hỏi lại khi tem khác)</label>
    <label class="check"><input type="checkbox" name="phu_luc" ${ov.phu_luc ? 'checked' : ''}> Ghi SN ở phụ lục kể cả khi dưới 30 SN</label>
    <p class="small muted">Từ 30 SN trên một dòng, chứng thư tự chuyển SN xuống phụ lục.</p>
    <div class="row" style="justify-content:flex-end"><button type="button" class="ghost" data-close>Huỷ</button><button type="button" data-act="ok">Lưu</button></div>`);
  const val = (name) => $(`[name="${name}"]`, body)?.value.trim() ?? '';
  let saved = false;
  const defaults = main ? MAIN_MUC : ACC_MUC.filter((m) => ['ky_ma_hieu', 'ref', 'lot'].includes(m.f) || (acc.truong || ['model', 'sn', 'year', 'maker', 'country']).includes(m.f));
  let muc = structuredClone((main ? g.item.muc : acc.muc) || defaults);
  const mucList = $('[data-muc-list]', body);
  const readMuc = () => $$('[data-muc-row]', mucList).forEach((el, i) => {
    muc[i].label = $('[data-muc-label]', el).value;
    const v = $('[data-muc-value]', el);
    if (v) muc[i].value = v.value;
  });
  const drawMuc = () => {
    const missing = defaults.filter((m) => !muc.some((x) => x.f === m.f));
    mucList.innerHTML = muc.map((m, i) => `<div class="muc-row" data-muc-row>
        <input data-muc-label value="${esc(m.label || '')}" placeholder="Tên mục">
        ${m.f ? `<span class="muted small muc-src">tự lấy: ${esc(MUC_SOURCE[m.f] || m.f)}</span>` : `<input data-muc-value value="${esc(m.value || '')}" placeholder="Nội dung">`}
        <button type="button" class="ghost small" data-muc="up" data-i="${i}" aria-label="Đưa mục lên" ${i ? '' : 'disabled'}>${icon('up')}</button>
        <button type="button" class="ghost small" data-muc="down" data-i="${i}" aria-label="Đưa mục xuống" ${i < muc.length - 1 ? '' : 'disabled'}>${icon('down')}</button>
        <button type="button" class="ghost small danger-text" data-muc="del" data-i="${i}" title="Xoá mục">${icon('trash')}</button>
      </div>`).join('') + (missing.length ? `<div class="row small" style="gap:4px;margin-top:4px"><span class="muted">Thêm lại mục có sẵn:</span>
        ${missing.map((m) => `<button type="button" class="linklike" data-muc="restore" data-f="${m.f}">${icon('plus')} ${esc(m.label)}</button>`).join('')}</div>` : '');
  };
  drawMuc();
  $('.muc-box', body).addEventListener('click', (e) => {
    const b = e.target.closest('[data-muc]');
    if (!b) return;
    readMuc();
    const i = Number(b.dataset.i);
    if (b.dataset.muc === 'add') muc.push({ label: '', value: '' });
    else if (b.dataset.muc === 'reset') muc = structuredClone(defaults);
    else if (b.dataset.muc === 'del') muc.splice(i, 1);
    else if (b.dataset.muc === 'up') [muc[i - 1], muc[i]] = [muc[i], muc[i - 1]];
    else if (b.dataset.muc === 'down') [muc[i + 1], muc[i]] = [muc[i], muc[i + 1]];
    else if (b.dataset.muc === 'restore') muc.push(structuredClone(defaults.find((m) => m.f === b.dataset.f)));
    drawMuc();
    if (b.dataset.muc === 'add') $$('[data-muc-label]', mucList).at(-1)?.focus();
  });
  if (onCancel) $('#dialog').addEventListener('close', () => { if (!saved) onCancel(); }, { once: true });
  $('[data-act="ok"]', body).addEventListener('click', () => {
    if (main) {
      const units = Math.round(Number(val('units')));
      if (!(units >= 1)) return toast('Số lượng máy phải từ 1 trở lên', true);
      for (const k of ['ten_hang', 'mo_ta', 'chu_so_huu', 'don_vi', 'tieu_de_pk', 'ky_ma_hieu', 'ref', 'lot']) g.item[k] = val(k);
      g.units = units;
    } else {
      for (const k of ['ten', 'ghi_chu', 'don_vi', 'ky_ma_hieu', 'ref', 'lot']) acc[k] = val(k);
      acc.sl_moi_may = Number(val('sl_moi_may')) || 0;
      acc.dong_them = val('dong_them').split('\n').map((s) => s.trim()).filter(Boolean);
      acc.co_tem = $('[name="co_tem"]', body).checked;
      acc.tem_src = 'user';
      if (acc.co_tem) acc.truong ||= ['model', 'sn', 'year', 'maker', 'country'];
    }
    readMuc();
    const cleaned = muc.filter((m) => m.f || (m.label || '').trim() || (m.value || '').trim());
    const target = main ? g.item : acc;
    if (JSON.stringify(cleaned) === JSON.stringify(defaults)) delete target.muc;
    else target.muc = cleaned;
    for (const k of ['model', 'maker', 'country', 'year']) ov[k] = val(k);
    ov.keep_doc = $('[name="keep_doc"]', body).checked;
    ov.phu_luc = $('[name="phu_luc"]', body).checked;
    ensureCells(g);
    if ((main || acc.co_tem) && val('sns') !== snText) {
      setRowSns(g, key, val('sns').split(/[;,\n]+/).map((s) => s.replace(/\s+/g, '')).filter(Boolean));
    }
    saved = true;
    save();
    closeDialog();
    after();
  });
}

function infoDialog(after) {
  const info = S.cert.data.info;
  const body = dialog(`
    <h2>Sửa thông tin chung</h2>
    <div class="grid two">${INFO_FIELDS.map((f) => infoField(f, 'name')).join('')}</div>
    <div class="row dlg-actions"><button type="button" class="ghost" data-close>Huỷ</button><button type="button" data-act="ok">Lưu</button></div>`, 'wide');
  $('[data-act="ok"]', body).addEventListener('click', () => {
    for (const [k] of INFO_FIELDS) info[k] = $(`[name="${k}"]`, body).value;
    save();
    closeDialog();
    after();
  });
}

// ---------------- step 1: draft from configuration files (three columns) ----------------
// Server: app/routes_cfg.py. The draft is a CertDraft (app/certdraft.py) kept in cert data cfg_draft; source snapshots in
// cfg_sources, chosen STTs in cfg_stts. Left: source lines, middle: editable tree, right: the certificate as Word prints it.

const CFG_KEYS = ['cfg_sources', 'cfg_stts', 'cfg_draft'];
const CFG_MAX_LEVEL = 4;
const CFG_QTY = /^(.*?):\s*(\d+(?:[.,]\d+)?)\s*([^\d():]*?)\s*(\([^()]*\))?\s*$/;
const cfgNum = (s) => { const m = String(s || '').match(/^\s*(\d+(?:[.,]\d+)?)/); return m ? Number(m[1].replace(',', '.')) : null; };
const cfgFmt = (n, unit) => (n == null ? '' : `${Number.isInteger(n) ? String(n).padStart(2, '0') : n} ${unit || ''}`.trim());
const cfgQty = (raw, per = '') => {
  const n = cfgNum(raw);
  return { n, unit: n == null ? '' : String(raw).replace(/^\s*\d+(?:[.,]\d+)?\s*/, '').trim(), raw: String(raw || '').trim(), per_machine: per };
};
const cfgSrcKey = (s) => (s ? [s.file, s.table ?? '', s.row ?? '', s.para ?? ''].join('|') : '');
const cfgPos = (s) => `bảng ${(s.table ?? 0) + 1} · dòng ${s.row ?? '?'}${s.para != null ? ` · đoạn ${s.para + 1}` : ''}`;
const cfgNorm = (s) => String(s || '').normalize('NFC').toLowerCase().replace(/^[\s\-–+•]+/, '').replace(/\s+/g, '');

function cfgFlat(nodes, out = []) {
  for (const n of nodes || []) { out.push(n); cfgFlat(n.children, out); }
  return out;
}
// rebuild children from a flat DFS list of nodes with .level: a node is a child of the nearest row above with level - 1
function cfgTree(list) {
  const root = [];
  const stack = [];
  for (const n of list) {
    n.children = [];
    n.level = Math.max(1, Math.min(n.level || 1, (stack.length ? stack[stack.length - 1].level : 0) + 1, CFG_MAX_LEVEL));
    while (stack.length && stack[stack.length - 1].level >= n.level) stack.pop();
    (stack.length ? stack[stack.length - 1].children : root).push(n);
    stack.push(n);
  }
  for (const n of list) if (n.children.length) n.intro = true;
  return root;
}
const cfgBlockEnd = (list, i) => { let j = i + 1; while (j < list.length && list[j].level > list[i].level) j++; return j; };
function cfgFind(id) {
  for (const m of S.cfg.draft?.machines || []) {
    if (m.id === id) return { m, node: null, list: cfgFlat(m.children), i: -1 };
    const list = cfgFlat(m.children);
    const i = list.findIndex((n) => n.id === id);
    if (i >= 0) return { m, node: list[i], list, i };
  }
  return null;
}
const cfgLabel = (id) => {
  const f = cfgFind(id);
  return !f ? '' : f.node ? `STT ${f.m.stt} · ${f.node.text || '(dòng trống)'}` : `STT ${f.m.stt} · ${f.m.title}`;
};

function cfgSync(res) {
  if (!S.cfg || !S.cert) return;
  S.cfg.files = res.files || S.cfg.files;
  S.cfg.machines = res.machines || S.cfg.machines;
  S.cfg.stts = res.stts || S.cfg.stts;
  if ('draft' in res) S.cfg.draft = res.draft;
  if (res.engine) S.cfg.engine = res.engine;
  Object.assign(S.cert.data, { cfg_sources: S.cfg.files, cfg_stts: S.cfg.stts, cfg_draft: S.cfg.draft });
}

let cfgTimer, cfgSeq = 0;
function cfgSave(delay = 400) {
  S.cfg.dirty = true;
  clearTimeout(cfgTimer);
  cfgTimer = setTimeout(cfgSaveNow, delay);
}
async function cfgSaveNow() {
  clearTimeout(cfgTimer);
  if (!S.cfg?.dirty || !S.cert) return;
  S.cfg.dirty = false;
  const seq = ++cfgSeq;
  const certId = S.cert.id;
  const status = $('#cfg-saved');
  if (status) status.textContent = 'Đang lưu…';
  try {
    const r = await api(`/api/certs/${certId}/cfg/draft`, { method: 'PUT', json: S.cfg.draft });
    if (seq !== cfgSeq || S.cert?.id !== certId) return;
    cfgSetPreview(r.html);
    if (status) status.textContent = 'Đã lưu';
  } catch (e) {
    S.cfg.dirty = true;
    if (status) status.textContent = '';
    toast('Lưu bản nháp thất bại: ' + e.message, true);
  }
}
function cfgSnap(msg) {
  S.cfg.undo.push(clone(S.cfg.draft));
  if (S.cfg.undo.length > HIST_MAX) S.cfg.undo.shift();
  if (msg) toast(msg, false, { label: 'Hoàn tác', run: cfgUndo });
}
function cfgUndo() {
  if (!S.cfg?.undo.length) return announce('Không còn thao tác để hoàn tác');
  S.cfg.draft = S.cert.data.cfg_draft = S.cfg.undo.pop();
  cfgRender();
  cfgSave(0);
  announce('Đã hoàn tác');
}

async function renderCfg() {
  const certId = S.cert.id;
  const incoming = pendingConfig?.cert === S.cert ? pendingConfig.files : null;
  pendingConfig = null;
  S.cfg = { files: [], machines: [], stts: [], draft: null, engine: {}, undo: [], sel: null, pick: null };
  $('#step').innerHTML = '<p class="muted">Đang tải…</p>';
  const res = await api(`/api/certs/${certId}/cfg/draft`);
  if (S.cert?.id !== certId || S.view !== 'cfg') return;
  cfgSync(res);
  S.cfg.pick = new Set(cfgDefaultStts());
  $('#step').innerHTML = `
    <section class="card" id="cfg-files" aria-labelledby="cfg-files-h">
      <div class="card-head"><h2 id="cfg-files-h">1. Chọn thiết bị từ bảng đáp ứng kỹ thuật</h2><a class="link-btn" href="#/cert/${certId}/1">${icon('left')} Thông tin chung</a></div>
      <div id="cfg-file-list" aria-live="polite"></div>
      <details class="plain" id="cfg-more" ${incoming || S.cfg.files.length ? '' : 'open'}><summary>Thêm tệp cấu hình</summary>
        ${dropZone('cfg-drop', 'Kéo thả hoặc chọn bảng đáp ứng kỹ thuật', '.docx, .doc', '.docx,.doc', true)}
      </details>
      <div id="cfg-pick"></div>
    </section>
    <section class="card cfg-issues" id="cfg-issues" aria-labelledby="cfg-issues-h" hidden></section>
    <section class="card cfg-editor" id="cfg-editor" aria-labelledby="cfg-editor-h" hidden></section>
    <div class="actionbar"><a class="btn ghost" href="#/cert/${certId}/1">${icon('left')} Thông tin chung</a>
      <span class="row tight"><button type="button" class="ghost" id="cfg-use">Dùng làm danh sách thiết bị (bước 2) ${icon('right')}</button>
      ${S.cert.data.groups.some((g) => g.source?.file && g.source.kind !== 'cfg') ? `<a class="btn" href="#/cert/${certId}/4">Xuất chứng thư ở bước 4</a>` : ''}
      <button type="button" id="cfg-export">Chỉ tải bản cấu hình (.docx)</button></span></div>`;
  bindDrop($('#cfg-drop'), (dt) => cfgUpload([...dt.files]), (input) => cfgUpload([...input.files]));
  $('#cfg-export').addEventListener('click', (e) => withBusy(e.currentTarget, 'Đang tạo file…', cfgExport));
  $('#cfg-use').addEventListener('click', cfgToGroups);
  cfgRender();
  if (incoming) await cfgUpload(incoming);
}

function cfgDefaultStts() {
  if (S.cfg.stts.length) return S.cfg.stts;
  const ms = S.cfg.machines;
  const fromRequest = new Set(S.cert.data.groups.map((g) => String(g.source?.stt || '')).filter(Boolean));
  const requested = ms.filter((m) => fromRequest.has(m.stt)).map((m) => m.stt);
  if (requested.length) return requested;
  // a file with one machine is there for that machine; from a file listing several the user picks
  const per = {};
  ms.forEach((m) => { per[m.file] = (per[m.file] || 0) + 1; });
  return ms.filter((m) => per[m.file] === 1).map((m) => m.stt);
}

function cfgRender() {
  if (!$('#cfg-files')) return;
  cfgRenderFiles();
  cfgRenderIssues();
  cfgRenderEditor();
  $('#cfg-export').disabled = !S.cfg.draft?.machines?.length;
  $('#cfg-use').disabled = !S.cfg.draft?.machines?.length;
}

function cfgRenderFiles() {
  const files = S.cfg.files;
  $('#cfg-file-list').innerHTML = files.map((f) => `
    <div class="file-row"><span class="badge success">${icon('check')} Đã tải lên</span>
      <div class="grow"><b>${icon('file')} ${esc(f.name)}</b><div class="small muted">${f.machines.length ? f.machines.map((m) => esc(`STT ${m.stt} · ${m.title}`)).join(' · ') : '<span class="danger-text">Không thấy máy chính nào</span>'} · ${f.lines.length} dòng</div></div>
      <button type="button" class="link-btn danger-text" data-cfg-del="${esc(f.sha)}">Xoá file…</button></div>`).join('');
  $$('[data-cfg-del]').forEach((b) => b.addEventListener('click', async () => {
    const f = files.find((x) => x.sha === b.dataset.cfgDel);
    if (!await ask(`Xoá file ${f.name}?`, '<p>Các máy của file này không còn để chọn. Bản nháp đã tạo giữ nguyên cho tới khi bạn tạo lại.</p>', { ok: 'Xoá file', danger: true })) return;
    cfgSync(await api(`/api/certs/${S.cert.id}/cfg/files/${encodeURIComponent(f.sha)}`, { method: 'DELETE' }));
    f.machines.forEach((m) => S.cfg.pick.delete(m.stt));
    cfgRender();
  }));
  const ms = S.cfg.machines;
  const pick = S.cfg.pick;
  const box = $('#cfg-pick');
  if (!ms.length) { box.innerHTML = ''; return; }
  box.innerHTML = `
    <fieldset class="cfg-stts"><legend>Chọn máy (STT) cho chứng thư này</legend>
      <div class="cfg-mlist">${ms.map((m) => `<label class="check cfg-m"><input type="checkbox" data-stt="${esc(m.stt)}" ${pick.has(m.stt) ? 'checked' : ''}>
        <span><b>STT ${esc(m.stt)}</b> · ${esc(m.title)} <span class="small muted">(${esc(m.file)})</span></span></label>`).join('')}</div>
      <div class="row cfg-build-row">
        <label class="field cfg-stt-field"><span>Hoặc gõ STT, cách nhau bằng dấu phẩy</span><input id="cfg-stt-text" placeholder="vd. 47, 199" value="${esc([...pick].join(', '))}" autocomplete="off"></label>
        <button type="button" id="cfg-build">${S.cfg.draft ? 'Tạo lại bản nháp' : 'Tạo bản nháp'} (${pick.size} máy)</button>
      </div>
      <div id="cfg-stt-note" class="small danger-text" role="status"></div>
    </fieldset>`;
  const refresh = () => {
    $$('[data-stt]', box).forEach((c) => { c.checked = pick.has(c.dataset.stt); });
    $('#cfg-build').textContent = `${S.cfg.draft ? 'Tạo lại bản nháp' : 'Tạo bản nháp'} (${pick.size} máy)`;
    $('#cfg-build').disabled = !pick.size;
  };
  $$('[data-stt]', box).forEach((c) => c.addEventListener('change', () => {
    c.checked ? pick.add(c.dataset.stt) : pick.delete(c.dataset.stt);
    $('#cfg-stt-text').value = [...pick].join(', ');
    $('#cfg-stt-note').textContent = '';
    refresh();
  }));
  $('#cfg-stt-text').addEventListener('input', (e) => {
    const typed = e.target.value.split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
    const known = new Set(ms.map((m) => m.stt));
    pick.clear();
    typed.filter((s) => known.has(s)).forEach((s) => pick.add(s));
    const unknown = typed.filter((s) => !known.has(s));
    $('#cfg-stt-note').textContent = unknown.length ? `Không có STT ${unknown.join(', ')} trong các file đã tải lên` : '';
    refresh();
  });
  $('#cfg-build').addEventListener('click', (e) => withBusy(e.currentTarget, 'Đang đọc file…', cfgBuild));
  refresh();
}

async function cfgUpload(files) {
  files = files.filter((f) => /\.docx?$/i.test(f.name) && !f.name.startsWith('~$'));
  if (!files.length) return toast('Chỉ hỗ trợ file Word .docx hoặc .doc', true);
  if (files.length > 20) return toast('Chọn tối đa 20 tệp mỗi lần.', true);
  if ($('#cfg-busy')) return toast('Đang đọc cấu hình. Vui lòng đợi.', true);
  const state = S.cfg;
  const fd = new FormData();
  files.forEach((f) => fd.append('files', f, f.name));
  const before = new Set(S.cfg.machines.map((m) => `${m.file}|${m.stt}`));
  $('#cfg-file-list').insertAdjacentHTML('afterbegin', `<p class="small" id="cfg-busy">${icon('clock')} Đang đọc ${files.length} tệp…</p>`);
  S.importing = (S.importing || 0) + 1;
  try {
    const res = await api(`/api/certs/${S.cert.id}/cfg/machines`, { method: 'POST', body: fd });
    if (S.cfg !== state || !$('#cfg-files')) return;
    cfgSync(res);
    const fresh = S.cfg.machines.filter((m) => !before.has(`${m.file}|${m.stt}`));
    const per = {};
    fresh.forEach((m) => { per[m.file] = (per[m.file] || 0) + 1; });
    if (!S.cfg.stts.length) fresh.filter((m) => per[m.file] === 1).forEach((m) => S.cfg.pick.add(m.stt));
    cfgRender();
    $('#cfg-more').open = !!res.errors?.length;
    if (res.errors?.length) toast(res.errors.join(' · '), true);
    else toast(`Đã đọc ${files.length} file: ${fresh.length} máy chính. Chọn STT rồi bấm “Tạo bản nháp”.`);
  } catch (e) {
    if (S.cfg !== state || !$('#cfg-files')) return;
    $('#cfg-busy')?.remove();
    $('#cfg-more').open = true;
    toast(`Không tải được file cấu hình: ${e.message}`, true);
  } finally {
    S.importing--;
  }
}

async function cfgBuild() {
  const stts = [...S.cfg.pick];
  if (!stts.length) return toast('Chọn ít nhất một máy (STT)', true);
  if (S.cfg.draft && S.cfg.undo.length && !await ask('Tạo lại bản nháp?', '<p>Các chỉnh sửa trên bản nháp hiện tại sẽ mất (bấm “Hoàn tác” ngay sau đó để lấy lại).</p>', { ok: 'Tạo lại' })) return;
  await cfgSaveNow();
  const prev = S.cfg.draft && clone(S.cfg.draft);
  const res = await api(`/api/certs/${S.cert.id}/cfg/build`, { method: 'POST', json: { stts } }).catch((e) => { toast(e.message, true); return null; });
  if (!res) return;
  if (prev) { S.cfg.undo.push(prev); }
  cfgSync(res);
  cfgRender();
  cfgSetPreview(res.html);
  const d = S.cfg.draft;
  const rows = d.machines.reduce((s, m) => s + cfgFlat(m.children).length, 0);
  toast(`Đã tạo bản nháp: ${d.machines.length} máy, ${rows} dòng cung cấp${d.unplaced?.length ? ` – ${d.unplaced.length} dòng nguồn cần xếp (màu đỏ)` : ''}.`);
  $('#cfg-editor').scrollIntoView({ block: 'start' });
}

// where an unplaced source line most likely belongs: after the last node above it in the same file and table
function cfgTarget(src) {
  let best = null;
  for (const m of S.cfg.draft.machines) {
    for (const n of [m, ...cfgFlat(m.children)]) {
      const s = n.source;
      if (!s || s.file !== src.file || s.table !== src.table || (s.row ?? 0) > (src.row ?? 0)) continue;
      if (!best || (s.row ?? 0) >= (best.s.row ?? 0)) best = { m, n, s };
    }
  }
  if (best) return { m: best.m, after: best.n === best.m ? null : best.n };
  const m = S.cfg.draft.machines.find((x) => x.source?.file === src.file) || S.cfg.draft.machines[S.cfg.draft.machines.length - 1];
  return m ? { m, after: null } : null;
}

function cfgNodeFrom(src, m) {
  const [first = '', ...rest] = String(src.text || '').split('\n').map((s) => s.trim()).filter(Boolean);
  const q = first.match(CFG_QTY);
  const node = { id: uid('n'), text: first, lines: rest, qty: { n: null, unit: '', raw: '', per_machine: '' }, level: 1, intro: false, children: [], label: {}, source: src };
  if (q) {
    const per = Number(q[2].replace(',', '.'));
    const n = per * (Number(m.qty?.n) || 1);
    node.text = [q[1].trim(), q[4]].filter(Boolean).join(' ');
    node.qty = { n, unit: q[3].trim(), raw: cfgFmt(n, q[3].trim()), per_machine: `${q[2]} ${q[3].trim()}`.trim() };
  }
  if (!q && /bao gồm\s*:?\s*$/i.test(first)) node.intro = true;
  return node;
}

function cfgPlace(index, where) {
  const d = S.cfg.draft;
  const src = d.unplaced[index];
  const m = d.machines.find((x) => x.id === where.m) || d.machines[0];
  if (!src || !m) return;
  cfgSnap();
  const list = cfgFlat(m.children);
  const node = cfgNodeFrom(src, m);
  const at = where.after ? list.findIndex((n) => n.id === where.after) : -1;
  if (at >= 0) {
    node.level = list[at].level;
    list.splice(cfgBlockEnd(list, at), 0, node);
  } else list.push(node);
  m.children = cfgTree(list);
  d.unplaced.splice(index, 1);
  cfgRender();
  cfgSave(0);
  cfgSelect(node.id);
  toast(`Đã thêm “${node.text}” vào STT ${m.stt}`, false, { label: 'Hoàn tác', run: cfgUndo });
}

function cfgRenderIssues() {
  const box = $('#cfg-issues');
  const d = S.cfg.draft;
  const un = d?.unplaced || [];
  const warns = d?.warnings || [];
  box.hidden = !un.length && !warns.length;
  if (box.hidden) { box.innerHTML = ''; return; }
  const options = (sel) => d.machines.map((m) => [
    `<option value="${esc(m.id)}|" ${sel === `${m.id}|` ? 'selected' : ''}>cuối STT ${esc(m.stt)}</option>`,
    ...cfgFlat(m.children).map((n) => `<option value="${esc(m.id)}|${esc(n.id)}" ${sel === `${m.id}|${n.id}` ? 'selected' : ''}>STT ${esc(m.stt)} · sau “${esc((n.text || '').slice(0, 50))}”</option>`),
  ].join('')).join('');
  box.innerHTML = `
    <h2 id="cfg-issues-h" class="danger-text">${icon('alert')} Cần xử lý: ${un.length ? `${un.length} dòng nguồn chưa có trong bản nháp` : ''}${un.length && warns.length ? ' · ' : ''}${warns.length ? `${warns.length} cảnh báo` : ''}</h2>
    ${un.length ? `<p class="small">Mọi dòng của phần cấu hình phải nằm trong chứng thư. Bấm “thêm vào …” để đưa dòng vào bản nháp (sửa lại sau ở cột giữa), hoặc chọn chỗ khác.</p>
    <ul class="cfg-unplaced">${un.map((s, i) => {
      const t = cfgTarget(s);
      const sel = t ? `${t.m.id}|${t.after?.id || ''}` : '';
      return `<li data-unplaced="${i}">
        <div class="grow"><div class="cfg-src-text">${esc(s.text)}</div><div class="small muted">${icon('file')} ${esc(s.file)} · ${esc(cfgPos(s))}</div></div>
        <span class="row tight"><button type="button" class="small" data-place="${i}">thêm vào ${t ? `STT ${esc(t.m.stt)}${t.after ? ` sau “${esc((t.after.text || '').slice(0, 30))}”` : ''}` : '…'}</button>
        <select class="place" data-place-to="${i}" aria-label="Chỗ thêm dòng “${esc(String(s.text).split('\n')[0].slice(0, 60))}”">${options(sel)}</select></span>
      </li>`;
    }).join('')}</ul>` : ''}
    ${warns.length ? `<ul class="cfg-warn">${warns.map((w, i) => `<li><span>${icon('alert')} ${esc(w)}</span> <button type="button" class="link-btn" data-warn-ok="${i}">Đã xem</button></li>`).join('')}</ul>` : ''}`;
  $$('[data-place]', box).forEach((b) => b.addEventListener('click', () => {
    const [m, after] = $(`[data-place-to="${b.dataset.place}"]`, box).value.split('|');
    cfgPlace(Number(b.dataset.place), { m, after });
  }));
  $$('[data-place-to]', box).forEach((s) => s.addEventListener('change', () => {
    const b = $(`[data-place="${s.dataset.placeTo}"]`, box);
    b.textContent = `thêm vào ${s.selectedOptions[0].textContent}`;
  }));
  $$('[data-warn-ok]', box).forEach((b) => b.addEventListener('click', () => {
    cfgSnap();
    d.warnings.splice(Number(b.dataset.warnOk), 1);
    cfgRenderIssues();
    cfgSave(0);
  }));
}

function cfgSourceCol() {
  const d = S.cfg.draft;
  const entries = new Map();
  const add = (s, id, unplaced = false) => {
    if (!s) return;
    const key = cfgSrcKey(s);
    const e = entries.get(key) || { s, ids: [], unplaced: false };
    if (id) e.ids.push(id);
    e.unplaced ||= unplaced;
    entries.set(key, e);
  };
  for (const m of d.machines) { add(m.source, m.id); cfgFlat(m.children).forEach((n) => add(n.source, n.id)); }
  (d.unplaced || []).forEach((s) => add(s, null, true));
  const order = [...new Set([...(d.files || []), ...S.cfg.files.map((f) => f.name)])];
  const list = [...entries.values()].sort((a, b) => (order.indexOf(a.s.file) - order.indexOf(b.s.file)) || ((a.s.table ?? 0) - (b.s.table ?? 0))
    || ((a.s.row ?? 0) - (b.s.row ?? 0)) || ((a.s.para ?? -1) - (b.s.para ?? -1)));
  const byFile = order.map((file) => [file, list.filter((e) => e.s.file === file)]).filter(([, l]) => l.length);
  return byFile.map(([file, l]) => {
    const full = S.cfg.files.find((f) => f.name === file);
    return `<div class="src-file"><h4>${icon('file')} ${esc(file)}</h4>
      <ol class="src-lines">${l.map((e) => {
        const machine = d.machines.find((m) => m.id === e.ids[0]);
        return `<li${machine ? ' class="src-machine"' : ''}><button type="button" class="src-line${e.unplaced ? ' unplaced' : ''}" data-nodes="${esc(e.ids.join(' '))}" data-src="${esc(cfgSrcKey(e.s))}">
          <span class="src-pos">${esc(cfgPos(e.s))}</span><span class="src-text">${esc(e.s.text)}</span>
          <span class="src-to">${e.unplaced ? `<span class="danger-text">${icon('alert')} Chưa có trong bản nháp</span>` : `${icon('right')} ${esc(e.ids.map(cfgLabel).join(' · '))}`}</span></button></li>`;
      }).join('')}</ol>
      ${full ? `<details class="plain"><summary>Toàn văn file (${full.lines.length} dòng)</summary><ol class="src-full">${full.lines.map((t) => `<li>${esc(t)}</li>`).join('')}</ol></details>` : ''}
    </div>`;
  }).join('') || '<p class="muted small">Chưa có dòng nguồn.</p>';
}

const CFG_TOOLS = [['out', 'outdent', 'Lùi ra một cấp (Alt+←)'], ['in', 'indent', 'Thụt vào một cấp (Alt+→)'], ['up', 'up', 'Lên trên (Alt+↑)'], ['down', 'down', 'Xuống dưới (Alt+↓)'],
  ['add', 'plus', 'Thêm dòng bên dưới'], ['del', 'trash', 'Xoá dòng']];

function cfgNodeRow(m, n, list, i) {
  const prev = list[i - 1];
  const can = { out: n.level > 1, in: !!prev && n.level <= prev.level && n.level < CFG_MAX_LEVEL,
    up: list.slice(0, i).reverse().find((x) => x.level <= n.level)?.level === n.level, down: list[cfgBlockEnd(list, i)]?.level === n.level, add: true, del: true };
  const name = n.text || 'dòng trống';
  const lines = n.lines || [];
  return `<li class="cfg-node lv-${n.level}${n.source ? '' : ' manual'}" data-node="${esc(n.id)}">
    <div class="cfg-node-main">
      <span class="cfg-bullet" aria-hidden="true">${n.level > 1 ? '–' : '•'}</span>
      <textarea class="ol-name cfg-text" data-f="text" rows="${Math.max(1, Math.ceil((n.text || '').length / 42))}" aria-label="Nội dung dòng (cấp ${n.level})" placeholder="Tên thiết bị / phụ kiện">${esc(n.text)}</textarea>
      <input class="cfg-qty compact" data-f="qty" value="${esc(n.qty?.raw || '')}" aria-label="Số lượng của “${esc(name)}”" placeholder="SL">
    </div>
    <div class="cfg-node-meta">
      <label class="check small" title="Dòng có các mục con, kết thúc bằng “Cung cấp bao gồm:”"><input type="checkbox" data-f="intro" ${n.intro ? 'checked' : ''}> <i>Cung cấp bao gồm:</i></label>
      ${lines.length ? '' : `<button type="button" class="link-btn" data-act="lines">${icon('plus')} Dòng phụ</button>`}
      ${n.source ? '' : '<span class="badge neutral" title="Dòng thêm tay, không có trong file cấu hình">Thêm tay</span>'}
      <span class="ol-tools">${CFG_TOOLS.map(([a, ico, t]) => `<button type="button" class="icon-btn${a === 'del' ? ' danger-text' : ''}" data-act="${a}" title="${t}" aria-label="${t}: ${esc(name)}" ${can[a] ? '' : 'disabled'}>${icon(ico)}</button>`).join('')}</span>
    </div>
    ${lines.length ? `<textarea class="cfg-lines" data-f="lines" rows="${Math.min(6, lines.length)}" aria-label="Dòng phụ của “${esc(name)}”, mỗi dòng một ý">${esc(lines.join('\n'))}</textarea>` : ''}
  </li>`;
}

function cfgMachineBlock(m, k, n) {
  const list = cfgFlat(m.children);
  return `<div class="cfg-machine" data-mid="${esc(m.id)}">
    <div class="cfg-mhead" data-node="${esc(m.id)}">
      <span class="ol-stt" title="STT theo file cấu hình">${esc(m.stt)}</span>
      <input class="ol-name ol-title" data-mf="title" value="${esc(m.title)}" aria-label="Tên máy STT ${esc(m.stt)}">
      <span class="ol-tools">
        <button type="button" class="icon-btn" data-mact="up" title="Đưa máy lên trên" aria-label="Đưa máy STT ${esc(m.stt)} lên trên" ${k ? '' : 'disabled'}>${icon('up')}</button>
        <button type="button" class="icon-btn" data-mact="down" title="Đưa máy xuống dưới" aria-label="Đưa máy STT ${esc(m.stt)} xuống dưới" ${k < n - 1 ? '' : 'disabled'}>${icon('down')}</button>
        <button type="button" class="icon-btn danger-text" data-mact="del" title="Bỏ máy khỏi bản nháp" aria-label="Bỏ máy STT ${esc(m.stt)} khỏi bản nháp">${icon('trash')}</button>
      </span>
    </div>
    <details class="cfg-mmeta plain"><summary>STT, số lượng, các dòng thông tin của máy</summary>
      <div class="grid two">
        <label class="field"><span>STT</span><input data-mf="stt" value="${esc(m.stt)}" inputmode="numeric"></label>
        <label class="field"><span>Số lượng máy</span><input data-mf="qty" value="${esc(m.qty?.raw || '')}"></label>
        <label class="field wide"><span>Các dòng thông tin (mỗi dòng một ý, giữ nguyên văn)</span><textarea data-mf="lines" rows="${Math.min(8, Math.max(2, (m.lines || []).length))}">${esc((m.lines || []).join('\n'))}</textarea></label>
        <label class="field wide"><span>Dòng kết (in nghiêng)</span><input data-mf="intro" value="${esc(m.intro || 'Cung cấp bao gồm:')}"></label>
      </div>
    </details>
    <ol class="cfg-nodes">${list.map((x, i) => cfgNodeRow(m, x, list, i)).join('')}</ol>
    <button type="button" class="link-btn" data-mact="add">${icon('plus')} Thêm dòng vào STT ${esc(m.stt)}</button>
  </div>`;
}

function cfgRenderEditor() {
  const box = $('#cfg-editor');
  const d = S.cfg.draft;
  box.hidden = !d;
  if (!d) { box.innerHTML = ''; return; }
  const sorted = d.machines.every((m, i, a) => !i || naturalSort(String(a[i - 1].stt), String(m.stt)) <= 0);
  const focus = document.activeElement?.closest?.('#cfg-tree') ? { id: document.activeElement.closest('[data-node]')?.dataset.node, f: document.activeElement.dataset.f || document.activeElement.dataset.mf, act: document.activeElement.dataset.act } : null;
  const scroll = $('#cfg-tree')?.scrollTop || 0;
  box.innerHTML = `
    <div class="card-head"><h2 id="cfg-editor-h">2. Bản nháp chứng thư</h2>
      <span class="row tight"><span class="small muted" id="cfg-saved" role="status"></span>
        <button type="button" class="ghost small" id="cfg-sort" ${sorted ? 'disabled title="Các máy đã theo thứ tự STT"' : ''}>Sắp xếp máy theo STT</button></span></div>
    ${S.cfg.engine?.parser === 'stub' || S.cfg.engine?.writer === 'stub' ? '<p class="small muted">Bộ đọc / bộ ghi chứng thư đang là bản thử (stub): kết quả chỉ để thử giao diện.</p>' : ''}
    <p class="small muted">Chọn một dòng để đối chiếu cả ba cột. Sửa nội dung và số lượng ở cột giữa. Dùng Alt + phím mũi tên để đổi cấp hoặc sắp xếp.</p>
    <div class="cfg3">
      <section class="cfg-col" aria-labelledby="cfg-src-h"><h3 id="cfg-src-h">Nguồn: file cấu hình</h3><div class="cfg-scroll" id="cfg-src">${cfgSourceCol()}</div></section>
      <section class="cfg-col" aria-labelledby="cfg-tree-h"><h3 id="cfg-tree-h">Bản nháp (sửa được)</h3><div class="cfg-scroll" id="cfg-tree">${d.machines.map((m, k) => cfgMachineBlock(m, k, d.machines.length)).join('') || '<p class="muted small">Bản nháp chưa có máy nào.</p>'}</div></section>
      <section class="cfg-col" aria-labelledby="cfg-prev-h"><h3 id="cfg-prev-h">Xem trước chứng thư (như file Word)</h3><div class="cfg-scroll" tabindex="0" aria-labelledby="cfg-prev-h" role="region"><div class="doc cfg-doc" id="cfg-doc">${S.cfg.html || '<p class="muted">Đang tạo bản xem trước…</p>'}</div></div></section>
    </div>`;
  $('#cfg-tree').scrollTop = scroll;
  cfgBindEditor(box);
  cfgMapPreview();
  if (S.cfg.html == null) api(`/api/certs/${S.cert.id}/cfg/preview`).then((r) => cfgSetPreview(r.html)).catch(() => {});
  if (focus?.id) {
    const row = $(`#cfg-tree [data-node="${CSS.escape(focus.id)}"]`);
    const el = row && ((focus.f && $(`[data-f="${focus.f}"], [data-mf="${focus.f}"]`, row)) || (focus.act && $(`[data-act="${focus.act}"]:not([disabled])`, row)) || $('input', row));
    el?.focus();
  }
  if (S.cfg.sel) cfgSelect(S.cfg.sel, 'tree');
}

function cfgSetPreview(html) {
  S.cfg.html = html || '<p class="danger-text">Không tạo được bản xem trước.</p>';
  const doc = $('#cfg-doc');
  if (!doc) return;
  doc.innerHTML = S.cfg.html;
  cfgMapPreview();
  if (S.cfg.sel) {
    const row = $(`#cfg-doc [data-cfg="${CSS.escape(S.cfg.sel)}"]`);
    row?.classList.add('is-sel');
  }
}

// preview rows -> draft ids: the writer's data-node when present, else the rows in draft order matched by their text
function cfgMapPreview() {
  const doc = $('#cfg-doc');
  if (!doc || !S.cfg.draft) return;
  const order = [];
  for (const m of S.cfg.draft.machines) { order.push([m.id, m.title]); cfgFlat(m.children).forEach((n) => order.push([n.id, n.text])); }
  const ids = new Set(order.map(([id]) => id));
  const rows = $$('tr', doc).filter((tr) => tr.querySelector('td'));
  if (rows.some((tr) => ids.has(tr.dataset.node))) {
    rows.forEach((tr) => { if (ids.has(tr.dataset.node)) tr.dataset.cfg = tr.dataset.node; });
    return;
  }
  let at = 0;
  for (const [id, text] of order) {
    const want = cfgNorm(text).slice(0, 40);
    if (!want) continue;
    for (let k = at; k < rows.length; k++) {
      if (cfgNorm(rows[k].textContent).includes(want)) { rows[k].dataset.cfg = id; at = k + 1; break; }
    }
  }
}

function cfgSelect(id, from) {
  S.cfg.sel = id;
  $$('#cfg-editor .is-sel').forEach((el) => el.classList.remove('is-sel'));
  if (!id) return;
  const tree = $(`#cfg-tree [data-node="${CSS.escape(id)}"]`);
  const src = $$('#cfg-src [data-nodes]').filter((b) => b.dataset.nodes.split(' ').includes(id));
  const row = $(`#cfg-doc [data-cfg="${CSS.escape(id)}"]`);
  [tree, ...src, row].forEach((el) => el?.classList.add('is-sel'));
  const near = (el) => el?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  if (from !== 'tree') near(tree);
  if (from !== 'src') near(src[0]);
  if (from !== 'prev') near(row);
}

function cfgEdit(id, fn, structural = '', found = null) {
  const f = found || cfgFind(id);
  if (!f) return;
  if (structural) cfgSnap();
  const parents = new Set(f.list.filter((n) => n.children?.length));
  fn(f);
  if (structural) {
    f.m.children = cfgTree(f.list);
    // a row that lost its last child keeps "Included equipment:" only when its own wording says so
    for (const n of parents) if (!n.children.length) n.intro = /bao gồm\s*:?\s*$/i.test(String(n.source?.text || n.text || '').split('\n')[0]);
    cfgRender();
    announce(structural);
  }
  cfgSave(structural ? 0 : 400);
}

function cfgNodeAct(id, act) {
  const f = cfgFind(id);
  if (!f?.node) return;
  const { list, i, node, m } = f;
  const end = cfgBlockEnd(list, i);
  if (act === 'in' || act === 'out') {
    const step = act === 'in' ? 1 : -1;
    if (act === 'in' && !(i > 0 && node.level <= list[i - 1].level && node.level < CFG_MAX_LEVEL)) return;
    if (act === 'out' && node.level <= 1) return;
    return cfgEdit(id, () => { for (let k = i; k < end; k++) list[k].level += step; }, act === 'in' ? `Đã thụt vào: cấp ${node.level + 1}` : `Đã lùi ra: cấp ${node.level - 1}`, f);
  }
  if (act === 'up') {
    let k = i - 1;
    while (k >= 0 && list[k].level > node.level) k--;
    if (k < 0 || list[k].level !== node.level) return;
    return cfgEdit(id, () => list.splice(k, 0, ...list.splice(i, end - i)), 'Đã chuyển lên', f);
  }
  if (act === 'down') {
    if (list[end]?.level !== node.level) return;
    const end2 = cfgBlockEnd(list, end);
    return cfgEdit(id, () => list.splice(i, 0, ...list.splice(end, end2 - end)), 'Đã chuyển xuống', f);
  }
  if (act === 'add') {
    const fresh = { id: uid('n'), text: '', lines: [], qty: { n: null, unit: '', raw: '', per_machine: '' }, level: node.level, intro: false, children: [], label: {}, source: null };
    cfgEdit(id, () => list.splice(end, 0, fresh), 'Đã thêm dòng', f);
    return $(`#cfg-tree [data-node="${fresh.id}"] [data-f="text"]`)?.focus();
  }
  if (act === 'del') {
    cfgEdit(id, () => {
      for (let k = i + 1; k < end; k++) list[k].level -= 1;
      list.splice(i, 1);
      if (node.source) (S.cfg.draft.unplaced ||= []).push(node.source);
    }, 'Đã xoá dòng', f);
    toast(`Đã xoá “${node.text || 'dòng trống'}”${node.source ? ' – dòng nguồn quay về danh sách cần xử lý' : ''}`, false, { label: 'Hoàn tác', run: cfgUndo });
    return;
  }
  if (act === 'lines') {
    node.lines = [''];
    cfgRender();
    $(`#cfg-tree [data-node="${CSS.escape(id)}"] [data-f="lines"]`)?.focus();
  }
}

function cfgMachineAct(mid, act) {
  const d = S.cfg.draft;
  const k = d.machines.findIndex((m) => m.id === mid);
  const m = d.machines[k];
  if (!m) return;
  if (act === 'add') {
    cfgSnap();
    const fresh = { id: uid('n'), text: '', lines: [], qty: { n: null, unit: '', raw: '', per_machine: '' }, level: 1, intro: false, children: [], label: {}, source: null };
    m.children.push(fresh);
    cfgRender();
    cfgSave(0);
    return $(`#cfg-tree [data-node="${fresh.id}"] [data-f="text"]`)?.focus();
  }
  if (act === 'del') {
    cfgSnap();
    d.machines.splice(k, 1);
    toast(`Đã bỏ máy STT ${m.stt} khỏi bản nháp`, false, { label: 'Hoàn tác', run: cfgUndo });
  } else {
    const to = act === 'up' ? k - 1 : k + 1;
    if (to < 0 || to >= d.machines.length) return;
    cfgSnap();
    d.machines.splice(to, 0, d.machines.splice(k, 1)[0]);
    announce(`Đã chuyển máy STT ${m.stt} ${act === 'up' ? 'lên' : 'xuống'}`);
  }
  cfgRender();
  cfgSave(0);
  if (act !== 'del') $(`#cfg-tree [data-mid="${CSS.escape(mid)}"] [data-mact="${act}"]:not([disabled])`)?.focus();
}

function cfgMachineField(m, f, value) {
  if (f === 'lines') m.lines = value.split('\n').map((s) => s.trimEnd()).filter((s) => s.trim());
  else if (f === 'qty') {
    const old = m.qty?.n;
    m.qty = { ...cfgQty(value), per_machine: m.qty?.per_machine || '' };
    // quantities follow the machine count where they still are per-machine × old count
    const count = m.qty.n;
    if (old && count && old !== count) {
      for (const n of cfgFlat(m.children)) {
        const per = cfgNum(n.qty?.per_machine);
        if (per != null && n.qty.n === per * old) n.qty = { ...n.qty, n: per * count, raw: cfgFmt(per * count, n.qty.unit) };
      }
    }
  } else m[f] = value;
}

function cfgBindEditor(box) {
  const tree = $('#cfg-tree', box);
  tree.addEventListener('input', (e) => {
    const el = e.target;
    const id = el.closest('[data-node], [data-mid]');
    if (el.dataset.mf) {
      const m = S.cfg.draft.machines.find((x) => x.id === el.closest('[data-mid]').dataset.mid);
      cfgMachineField(m, el.dataset.mf, el.value);
      if (el.dataset.mf === 'stt') $('.ol-stt', el.closest('[data-mid]')).textContent = el.value;
      return cfgSave();
    }
    if (!el.dataset.f || !id) return;
    cfgEdit(id.dataset.node, ({ node }) => {
      if (el.dataset.f === 'text') node.text = el.value.replace(/\s*\n\s*/g, ' ');
      if (el.dataset.f === 'qty') node.qty = { ...cfgQty(el.value, node.qty?.per_machine || '') };
      if (el.dataset.f === 'lines') node.lines = el.value.split('\n').map((s) => s.trimEnd());
      if (el.dataset.f === 'intro') node.intro = el.checked;
    });
  });
  tree.addEventListener('change', (e) => {
    const el = e.target;
    if (el.dataset.f === 'lines') {
      cfgEdit(el.closest('[data-node]').dataset.node, ({ node }) => { node.lines = node.lines.filter((s) => s.trim()); });
      if (!el.value.trim()) cfgRender();
    }
    if (el.dataset.mf && ['stt', 'qty'].includes(el.dataset.mf)) cfgRender();
  });
  tree.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-act], button[data-mact]');
    const row = e.target.closest('[data-node]') || e.target.closest('[data-mid]')?.querySelector('[data-node]');
    if (row) cfgSelect(row.dataset.node, 'tree');
    if (!b || b.disabled) return;
    if (b.dataset.act) cfgNodeAct(b.closest('[data-node]').dataset.node, b.dataset.act);
    else cfgMachineAct(b.closest('[data-mid]').dataset.mid, b.dataset.mact);
  });
  tree.addEventListener('focusin', (e) => {
    const row = e.target.closest('[data-node]');
    if (row && row.dataset.node !== S.cfg.sel) cfgSelect(row.dataset.node, 'tree');
  });
  tree.addEventListener('keydown', (e) => {
    const row = e.target.closest('.cfg-node');
    if (row && e.key === 'Enter' && e.target.dataset.f === 'text') {
      e.preventDefault();
      return cfgNodeAct(row.dataset.node, 'add');
    }
    if (!e.altKey || !row || e.target.dataset.f === 'lines') return;
    const act = { ArrowLeft: 'out', ArrowRight: 'in', ArrowUp: 'up', ArrowDown: 'down' }[e.key];
    if (!act) return;
    e.preventDefault();
    cfgNodeAct(row.dataset.node, act);
    $(`#cfg-tree [data-node="${CSS.escape(row.dataset.node)}"] [data-f="${e.target.dataset.f || 'text'}"]`)?.focus();
  });
  $('#cfg-src', box).addEventListener('click', (e) => {
    const b = e.target.closest('.src-line');
    if (!b) return;
    const ids = b.dataset.nodes.split(' ').filter(Boolean);
    if (ids.length) return cfgSelect(ids[ids.length > 1 && ids[0] === S.cfg.sel ? 1 : 0], 'src');
    const li = $$('#cfg-issues [data-unplaced]').find((x) => cfgSrcKey(S.cfg.draft.unplaced[Number(x.dataset.unplaced)]) === b.dataset.src);
    li?.scrollIntoView({ block: 'center' });
    $('[data-place]', li || document.createElement('i'))?.focus();
  });
  $('#cfg-doc', box).addEventListener('click', (e) => {
    const tr = e.target.closest('[data-cfg]');
    if (tr) cfgSelect(tr.dataset.cfg, 'prev');
  });
  $('#cfg-sort', box).addEventListener('click', () => {
    cfgSnap('Đã sắp xếp máy theo STT');
    S.cfg.draft.machines.sort((a, b) => naturalSort(String(a.stt), String(b.stt)));
    cfgRender();
    cfgSave(0);
  });
}

async function cfgExport() {
  await cfgSaveNow();
  try {
    const r = await api(`/api/certs/${S.cert.id}/cfg/export`);
    const blob = await r.blob();
    const cd = r.headers.get('content-disposition') || '';
    const name = decodeURIComponent((cd.match(/filename\*=UTF-8''([^;]+)/) || [])[1] || 'chung-thu.docx');
    const url = URL.createObjectURL(blob);
    Object.assign(document.createElement('a'), { href: url, download: name }).click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    announce(`Đã tải ${name}`);
  } catch (e) {
    toast(`Xuất thất bại: ${e.message}`, true);
  }
}

// the draft as the step-2 device list (groups), so photos, label review and the usual export work on it
const CFG_FIELD = [
  [/^model(\/ký mã hiệu)?$/, 'model'], [/^(ký )?mã hiệu$/, 'ky_ma_hieu'], [/^ref( no\.?)?$/, 'ref'],
  [/^(ký mã hiệu|model)\/(mã sản phẩm|ref)$/, 'model_ref'],
  [/^nhãn hiệu$/, 'nhan_hieu'], [/^hãng,? nước chủ sở hữu$/, 'chu_so_huu'],
  [/^hãng (sản xuất|sx)/, 'hang_sx'], [/^(xuất xứ|nước (sản xuất|sx))$/, 'nuoc_sx'],
];
function cfgFields(lines, label) {
  const out = { dong_them: [] };
  const refs = new Set();
  for (const line of lines || []) {
    const kv = line.match(/^([^:：]+)[:：](.*)$/);
    const key = (kv?.[1] || '').normalize('NFC').trim().toLowerCase().replace(/\s+/g, ' ').replace(/\s*\/\s*/g, '/')
      .replace(/ (máy|thiết bị) chính$/, '');
    const field = CFG_FIELD.find(([re]) => re.test(key))?.[1];
    const value = kv?.[2].trim();
    if (!field || !value) {
      out.dong_them.push(line);
    } else if (field === 'model_ref') {
      // Only paired headings imply two values. A slash in an ordinary model is part of its name.
      const slash = value.lastIndexOf('/');
      const paired = slash > 0 && slash < value.length - 1;
      const modelField = key.startsWith('model') ? 'model' : 'ky_ma_hieu';
      out[modelField] ||= paired ? value.slice(0, slash).trim() : value;
      if (paired) refs.add(value.slice(slash + 1).trim());
    } else if (field === 'ref') {
      refs.add(value);
    } else {
      out[field] ||= value;
    }
  }
  out.model ||= out.ky_ma_hieu || label?.model || '';
  out.ref = [...refs].join('; ') || label?.ref || '';
  return out;
}
function cfgGroup(m) {
  const units = Math.max(1, Number(m.qty?.n) || 1);
  const head = cfgFields(m.lines, m.label);
  const nodes = cfgFlat(m.children);
  if (nodes[0]?.main || /^máy chính$/i.test((nodes[0]?.text || '').trim())) {
    const body = nodes.shift();
    const f = cfgFields(body.lines, body.label);
    head.model ||= f.model;
    head.ky_ma_hieu ||= f.ky_ma_hieu;
    head.ref ||= f.ref;
  }
  const phu_kien = nodes.map((n, i) => {
    const f = cfgFields(n.lines, n.label);
    const per = cfgNum(n.qty?.per_machine) ?? (n.qty?.n != null ? n.qty.n / units : 1);
    const { model, ref, dong_them } = f; // A REF can identify a consumable without implying a serial number.
    return { key: `a${i + 1}`, ten: ['', '- ', '+ '][Math.min(3, n.level) - 1] + (n.text || ''), ghi_chu: '', sl_moi_may: per, don_vi: n.qty?.unit || 'cái',
      co_tem: !!model, tem_src: 'cfg', cong_thuc: '', ky_ma_hieu: f.ky_ma_hieu || '', ref, lot: '', sn_doc: [], model, hang: f.hang_sx || '', nuoc: f.nuoc_sx || '',
      ...(model ? { truong: ['model', 'sn', 'year', 'maker', 'country'], nhan_dien: '' } : {}), dong_them };
  });
  const item = { ...newItem(m.title || ''), key: head.model || head.ref || m.title || '', model: head.model, ref: head.ref, ky_ma_hieu: head.ky_ma_hieu || '', nhan_hieu: head.nhan_hieu || '',
    hang_sx: head.hang_sx || '', chu_so_huu: head.chu_so_huu || '', nuoc_sx: head.nuoc_sx || '', don_vi: m.qty?.unit || 'cái', phu_kien };
  const src = m.source || {};
  const g = { id: uid('g'), model_key: item.key, item, units, source: { file: src.file || '', stt: String(m.stt || ''), kind: 'cfg', cfg: m.id }, overrides: {}, cells: {}, tray: [] };
  ensureCells(g);
  return g;
}
async function cfgToGroups() {
  const d = S.cert.data;
  const machines = S.cfg.draft?.machines || [];
  if (!machines.length) return;
  const withPhotos = d.groups.filter((g) => S.images.some((i) => i.group_id === g.id));
  if (withPhotos.length) return toast(`Chứng thư đã có ảnh cho ${withPhotos.length} thiết bị – không thay danh sách thiết bị được. Tạo chứng thư mới cho bản nháp này.`, true);
  if (d.groups.length && !await ask(`Thay ${d.groups.length} thiết bị hiện có?`, '<p>Danh sách thiết bị ở bước 2 sẽ là các máy của bản nháp cấu hình.</p>', { ok: 'Thay danh sách', danger: true })) return;
  await cfgSaveNow();
  d.groups = machines.map(cfgGroup);
  await saveNow();
  toast(`Đã tạo ${d.groups.length} thiết bị từ bản nháp cấu hình. Tải ảnh tem ở bước này.`);
  location.hash = `#/cert/${S.cert.id}/2`;
}

// ---------------- step 4: preview ----------------

function dedupeSns() {
  const d = S.cert.data;
  const allowed = new Set(d.dupSnOk || []);
  const seen = new Map();
  const removed = [];
  for (const g of d.groups) {
    if (!g.item) continue;
    ensureCells(g);
    for (const r of labeledRows(g)) for (const col of g.cells[r.key] || []) for (const id of [...col]) {
      const chip = d.chips[id];
      const sn = normSn(chip?.sn);
      if (!sn || allowed.has(sn)) continue;
      const first = seen.get(sn);
      if (!first) { seen.set(sn, { g, id, key: r.key }); continue; }
      if (first.g !== g || first.key !== r.key || touched(chip) || touched(d.chips[first.id])) continue;
      if (!sameLabelBranch(chip, d.chips[first.id])) continue;
      removed.push(chip.sn);
      for (const imgId of chip.images || []) {
        const keep = d.chips[first.id];
        if (!keep.images.includes(imgId)) keep.images.push(imgId);
        d.placed[imgId] = first.id;
      }
      removeChip(g, id);
    }
  }
  return removed;
}

async function renderPreview() {
  const cert = S.cert;
  const expanded = new Set($$('#step details[open][id]').map((el) => el.id));
  syncChips();
  const before = JSON.stringify({ groups: S.cert.data.groups, chips: S.cert.data.chips, placed: S.cert.data.placed });
  const removed = dedupeSns();
  if (removed.length) {
    toast(`Đã xoá ${removed.length} SN trùng: ${[...new Set(removed)].join('; ')}`, false, {
      label: 'Hoàn tác',
      run: () => {
        Object.assign(S.cert.data, JSON.parse(before));
        S.cert.data.dupSnOk = [...new Set([...(S.cert.data.dupSnOk || []), ...removed.map(normSn)])];
        save();
        renderPreview();
      },
    });
  }
  await saveNow();
  const fromDraft = S.cert.data.groups.some(isDraftGroup);
  const [p, plan, draftDoc] = await Promise.all([api(`/api/certs/${S.cert.id}/preview`),
    fromDraft ? api(`/api/certs/${S.cert.id}/draft-changes`).catch(() => null) : null,
    fromDraft ? api(`/api/certs/${S.cert.id}/draft-preview`).catch(() => null) : null]);
  if (S.step !== 4 || S.cert !== cert) return;
  const draftHtml = draftDoc?.html || '';
  const rowId = (r) => `row-${r.group_id}-${r.key}`;
  const flagged = p.rows.filter((r) => r.issues?.length);
  const general = p.general || [];
  const total = flagged.reduce((n, r) => n + r.issues.length, 0) + general.length;
  const unplacedImages = trayImgs().length;
  const unplacedTags = cert.data.groups.reduce((n, g) => n + (g.tray || []).filter(id => cert.data.chips[id] && labelTitle(cert.data.chips[id])).length, 0);
  const omitted = [unplacedImages && `${unplacedImages} ảnh`, unplacedTags && `${unplacedTags} tem`].filter(Boolean).join(', ');
  const issueItems = [
    ...flagged.flatMap((r) => r.issues.map((x) => ({ r, x }))),
  ];
  const done = S.cert.status === 'exported' ? (S.lastExport?.[S.cert.id] || { at: S.cert.exported_at }) : null;
  $('#step').innerHTML = `
    ${done ? `<section class="done-panel" role="status" aria-labelledby="done-title">
      <div class="row spread">
        <div><h3 id="done-title"><span class="badge success">${icon('check')} Đã xuất</span> ${done.name ? esc(done.name) : 'Chứng thư đã được xuất'}</h3>
          <div class="small muted">${done.at ? `Lúc ${esc(fmtWhen(done.at))} · ` : ''}Ảnh sẽ tự xoá sau 90 ngày kể từ lần xuất cuối. Sửa tiếp rồi xuất lại nếu cần.</div></div>
        <button type="button" class="ghost" id="redownload">${icon('download')}${done.url ? 'Tải lại file' : 'Xuất & tải lại'}</button>
      </div>
      ${done.warnings?.length ? `<details class="plain"><summary class="small">Đã xuất kèm ${done.warnings.length} cảnh báo bạn chấp nhận</summary><ul class="small">${done.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></details>` : ''}
    </section>` : ''}
    ${total || omitted ? `<details id="export-issues" class="review-summary notice">
      <summary>Cần kiểm tra · ${total} mục${omitted ? ` · ${omitted} chưa xếp, không xuất` : ''}</summary>
      ${flagged.map((r) => `<div class="review-line">
        <a href="#" data-jump="${esc(rowId(r))}">${esc([r.stt, r.lines[0]?.[0]].filter(Boolean).join('. '))}</a>
        <ul>${r.issues.map((x) => `<li class="${lvl(x.level)}-text">${esc(x.text)}</li>`).join('')}</ul>
        <button type="button" class="link-btn fix-link" data-fix-group="${esc(r.group_id)}" data-fix-key="${esc(r.key)}">Đối chiếu</button>
      </div>`).join('')}
      ${general.length ? `<ul class="general-issues">${general.map((w) => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}
    </details>` : '<div class="banner success" data-no-warnings role="status">Không có cảnh báo.</div>'}
    ${plan?.base ? draftPanel(plan) : ''}
    ${fromDraft && (!plan?.base || !draftHtml) ? '<div class="banner warning">Không xem được bản nháp Word. Hãy kiểm tra tệp gốc trước khi xuất.</div>' : ''}
    ${draftHtml ? `<div class="doc draft-doc">${draftHtml}</div>
    <details class="plain row-check" id="row-check"><summary>Kiểm tra và sửa từng dòng</summary>` : ''}
    <div class="doc">
      ${certificateHead(p)}
      <table class="result">
        <thead><tr><th>STT</th><th>Tên hàng, chủng loại</th><th>Số lượng</th></tr></thead>
        <tbody>${p.rows.map((r) => `<tr id="${esc(rowId(r))}" class="${r.issues?.length ? 'flag' : ''}">
          <td class="stt"><b>${esc(r.stt)}</b></td>
          <td>${certificateLines(r.lines)}
            <div class="review-tools">
            <div class="row tight">
              <button type="button" class="link-btn" data-fix-group="${esc(r.group_id)}" data-fix-key="${esc(r.key)}">Đối chiếu tem</button>
              <button type="button" class="link-btn" data-edit-row="${esc(r.group_id)}" data-key="${esc(r.key)}">Sửa dòng</button>
              ${r.kind === 'main' ? `<button type="button" class="link-btn" data-add-acc="${esc(r.group_id)}" title="Thêm thiết bị đi kèm">${icon('plus')} Đi kèm</button>` : ''}
              <button type="button" class="icon-btn" data-del-row="${esc(r.group_id)}" data-key="${esc(r.key)}" title="${r.kind === 'main' ? 'Xoá cả thiết bị (máy chính và thiết bị đi kèm)' : 'Xoá dòng này'}" aria-label="${r.kind === 'main' ? 'Xoá cả thiết bị' : 'Xoá dòng này'}">${icon('trash')}</button>
            </div>
            ${checkTags(r.checks, { group: r.group_id, row: r.key }, r.issues)}
            </div>
          </td>
          <td class="qty" title="${esc(r.formula)}">${esc(r.qty)}</td>
        </tr>`).join('')}</tbody>
      </table>
      ${certificateEnd(p)}
    </div>
    ${draftHtml ? '</details>' : ''}
    <div class="actionbar">
      <a class="btn ghost back" href="#/cert/${S.cert.id}/3">${icon('left')}<span class="back-lbl"> Duyệt chứng thư</span></a>
      <div class="row">
        <button type="button" class="ghost" id="add-group-preview">${icon('plus')} Thêm thiết bị</button>
        <button type="button" class="ghost" id="edit-info">${icon('edit')} Thông tin chung</button>
        <button type="button" id="export">${done ? 'Xuất lại (.docx)' : total ? `Xuất chứng thư (còn ${total} cảnh báo)` : 'Xuất chứng thư (.docx)'}</button>
      </div>
    </div>`;
  $$('#step details[id]').forEach((el) => { if (expanded.has(el.id)) el.open = true; });
  window.refreshAstra?.();
  $$('[data-jump]').forEach((a) => a.addEventListener('click', (e) => {
    e.preventDefault();
    const tr = document.getElementById(a.dataset.jump);
    if (!tr) return;
    const box = tr.closest('details');
    if (box) box.open = true;
    tr.scrollIntoView({ behavior: 'smooth', block: 'center' });
    tr.classList.remove('pulse');
    void tr.offsetWidth;
    tr.classList.add('pulse');
  }));
  $('#edit-info').addEventListener('click', () => infoDialog(() => openCert(S.cert.id, 4)));
  $('#add-group-preview').addEventListener('click', () => {
    const d = S.cert.data;
    const g = {
      id: uid('g'), model_key: uid('m'), units: 1, overrides: {}, cells: {}, tray: [],
      item: { ten_hang: 'Thiết bị mới', mo_ta: '', model: '', ky_ma_hieu: '', hang_sx: '', nuoc_sx: '', chu_so_huu: '', don_vi: 'máy', nhan_dien: '', phu_kien: [] },
    };
    d.groups.push(g);
    ensureCells(g);
    rowDialog(g, 'main', renderPreview, () => { d.groups = d.groups.filter((x) => x !== g); });
  });
  $$('[data-add-acc]').forEach((b) => b.addEventListener('click', () => {
    const g = S.cert.data.groups.find((x) => x.id === b.dataset.addAcc);
    if (!g?.item) return;
    const acc = { key: uid('a'), ten: '', ghi_chu: '', sl_moi_may: 1, don_vi: 'cái', co_tem: false, cong_thuc: '', ky_ma_hieu: '', dong_them: [] };
    g.item.phu_kien.push(acc);
    rowDialog(g, acc.key, renderPreview, () => { g.item.phu_kien = g.item.phu_kien.filter((a) => a !== acc); });
  }));
  $$('[data-edit-row]').forEach((b) => b.addEventListener('click', () => {
    const g = S.cert.data.groups.find((x) => x.id === b.dataset.editRow);
    if (g?.item) rowDialog(g, b.dataset.key, renderPreview);
  }));
  $$('[data-del-row]').forEach((b) => b.addEventListener('click', async () => {
    const g = S.cert.data.groups.find((x) => x.id === b.dataset.delRow);
    if (!g) return;
    const done = await withBusy(b, 'Đang xoá…', async () => (b.dataset.key === 'main' ? deleteGroup(g) : deleteAccessory(g, b.dataset.key)));
    if (done) {
      b.closest('tr')?.remove();
      renderPreview();
    }
  }));
  $$('[data-fix-group]').forEach((a) => a.addEventListener('click', (e) => {
    e.preventDefault();
    S.focusRow = { group: a.dataset.fixGroup, key: a.dataset.fixKey };
    (S.reviewFilter ||= {})[a.dataset.fixGroup] = 'all';
    location.hash = `#/cert/${S.cert.id}/3`;
  }));
  $('#redownload')?.addEventListener('click', () => {
    const last = S.lastExport?.[S.cert.id];
    if (last?.url) Object.assign(document.createElement('a'), { href: last.url, download: last.name }).click();
    else exportDocx([]);
  });
  $$('[data-pick]').forEach((box) => box.addEventListener('change', () => {
    const d = S.cert.data;
    const picks = new Set(d.draft_picks || []);
    if (box.checked) picks.add(box.dataset.pick);
    else picks.delete(box.dataset.pick);
    d.draft_picks = [...picks];
    renderPreview();
  }));
  $('#export').addEventListener('click', async () => {
    const warnings = [...issueItems.map(({ r, x }) => `${r.lines[0]?.[0] || ''}: ${x.text}`), ...general];
    if (plan?.base) {
      if (!await ask(`Xuất bản nháp · ${plan.changes.length} thay đổi`, draftChangeList(plan, true) + noticeList(warnings), { ok: total ? 'Vẫn xuất' : 'Xuất chứng thư', cancel: 'Quay lại' })) return;
    } else if (total && !await ask(`Cần kiểm tra · ${total} mục`, `${omitted ? `<p>${omitted} chưa xếp, không xuất.</p>` : ''}${noticeList(warnings, 'Chi tiết')}`, { ok: 'Vẫn xuất', cancel: 'Quay lại sửa' })) return;
    await withBusy($('#export'), 'Đang tạo file…', () => exportDocx(warnings));
  });
}

// ---------------- export into the draft certificate ----------------
// A certificate made from a draft exports the draft itself (server app/draft_export.py): only SN and values the draft left
// blank or the user changed are written into it, everything else stays as drafted.

function draftChangeList(plan, short = false) {
  const changes = plan.changes.map((c) => `<li><b>${esc(c.row)} · ${esc(c.label)}</b>
    <span>${c.old ? `${esc(c.old)} → ` : ''}${esc(c.new)}</span></li>`);
  const kept = plan.conflicts.filter((c) => !c.picked).length;
  return `${changes.length ? `<ul class="draft-changes">${changes.join('')}</ul>` : '<p class="small">Giữ nguyên bản nháp.</p>'}
    ${short && kept ? `<p class="small">Giữ dữ liệu bản nháp tại ${kept} mục khác ảnh.</p>` : ''}
    ${short ? noticeList(plan.notes, 'Lưu ý khi xuất') : ''}`;
}

function draftPanel(plan) {
  const files = [...new Set(S.cert.data.groups.filter(isDraftGroup).map((g) => g.source.file))];
  return `<section class="draft-export" aria-label="Bản nháp Word">
    <details class="notice" id="draft-edits"><summary>Thay đổi trong bản nháp · ${plan.changes.length}</summary>
      <p class="small muted">${esc(files.join(', '))}</p>${draftChangeList(plan)}
    </details>
    ${plan.conflicts.length ? `<details class="notice" id="draft-diffs"><summary>Khác với ảnh · ${plan.conflicts.length} mục</summary>
      <p class="small muted">Giữ bản nháp nếu không chọn ảnh.</p>
      <div class="table-scroll"><table class="list small"><thead><tr><th>Mục</th><th>Bản nháp</th><th>Ảnh</th><th>Dùng ảnh</th></tr></thead>
      <tbody>${plan.conflicts.map((c) => `<tr><td>${esc(c.row)} · ${esc(c.label)}</td><td>${esc(c.draft)}</td><td>${esc(c.photo)}</td>
        <td>${c.pickable ? `<input type="checkbox" aria-label="Dùng ảnh: ${esc(c.row)} · ${esc(c.label)}" data-pick="${esc(c.id)}" ${c.picked ? 'checked' : ''}>` : 'Sửa trong Word'}</td></tr>`).join('')}</tbody>
      </table></div></details>` : ''}
    ${noticeList(plan.notes, 'Lưu ý khi xuất')}
  </section>`;
}

async function exportDocx(warnings) {
  try {
    const r = await api(`/api/certs/${S.cert.id}/export`, { method: 'POST' });
    const blob = await r.blob();
    const cd = r.headers.get('content-disposition') || '';
    const name = decodeURIComponent((cd.match(/filename\*=UTF-8''([^;]+)/) || [])[1] || 'chung-thu.docx');
    const prev = S.lastExport?.[S.cert.id];
    if (prev?.url) URL.revokeObjectURL(prev.url);
    const url = URL.createObjectURL(blob);
    Object.assign(document.createElement('a'), { href: url, download: name }).click();
    (S.lastExport ||= {})[S.cert.id] = { name, url, at: Date.now() / 1000, warnings };
    S.cert.status = 'exported';
    S.cert.exported_at = Date.now() / 1000;
    const st = $('#cert-status');
    if (st) st.innerHTML = statusBadge();
    renderSide();
    announce(`Đã xuất ${name}`);
    trainCollectCert();
    if (S.step === 4) renderPreview();
  } catch (e) {
    toast(`Xuất thất bại: ${e.message}`, true);
  }
}

// ---------------- catalog ----------------

const MAIN_FIELDS = [
  ['key', 'Mã model (duy nhất)'], ['ten_hang', 'Tên hàng (tiếng Việt)'], ['mo_ta', 'Mô tả trong ngoặc'],
  ['model', 'Mã sản phẩm'], ['nhan_hieu', 'Nhãn hiệu'], ['hang_sx', 'Hãng sản xuất'],
  ['chu_so_huu', 'Hãng, nước chủ sở hữu'], ['nuoc_sx', 'Nước sản xuất'], ['don_vi', 'Đơn vị tính (máy/cái)'],
  ['nhan_dien', 'Gợi ý cho AI nhận diện tem máy chính'],
];
const SHOW_FIELDS = [['model', 'Model'], ['sn', 'SN'], ['year', 'Năm SX'], ['maker', 'Hãng'], ['country', 'Nước SX']];

function renderCatalog(key) {
  S.cert = null;
  if (!S.catEdit) S.catEdit = clone(S.catalog);
  const list = S.catEdit;
  S.catKey = key && list.some((c) => c.key === key) ? key : list[0]?.key;
  const item = list.find((c) => c.key === S.catKey);
  $('#app').innerHTML = `
    <div class="row spread" style="margin-bottom:12px">
      <h1>Danh mục sản phẩm</h1>
      <div class="row"><button class="ghost" id="cat-reset">Huỷ thay đổi</button><button id="cat-save">Lưu danh mục</button></div>
    </div>
    <div class="catalog-layout">
      <div class="card models" id="cat-models">
        ${list.length ? pickBar() : ''}
        ${list.map((c) => `<div class="pick-row">${pickBox('models', c.key, `Chọn model ${c.key}`)}<a href="#/catalog/${encodeURIComponent(c.key)}" class="${c.key === S.catKey ? 'active' : ''}">${esc(c.key)}<div class="muted small">${esc(c.ten_hang)}</div></a></div>`).join('')}
        <button class="ghost small" id="cat-add" style="margin-top:10px">${icon('plus')} Thêm model</button>
      </div>
      <div>${item ? catalogForm(item) : '<div class="card muted">Chưa có model nào.</div>'}</div>
    </div>`;
  $('#cat-add').addEventListener('click', () => {
    let n = 1;
    while (list.some((c) => c.key === `MODEL-${n}`)) n++;
    list.push({ key: `MODEL-${n}`, ten_hang: '', mo_ta: '', model: '', nhan_hieu: '', hang_sx: '', chu_so_huu: '', nuoc_sx: '', don_vi: 'máy', nhan_dien: '', phu_kien: [] });
    location.hash = `#/catalog/MODEL-${n}`;
  });
  $('#cat-reset').addEventListener('click', () => { S.catEdit = null; renderCatalog(S.catKey); });
  $('#cat-save').addEventListener('click', async () => {
    try {
      S.catalog = await api('/api/catalog', { method: 'PUT', json: S.catEdit });
      S.catEdit = clone(S.catalog);
      toast('Đã lưu danh mục sản phẩm');
    } catch (e) {
      toast(e.message, true);
    }
  });
  if (item) bindCatalogForm(item);
  pickCatalog(item);
}

function catalogForm(item) {
  return `
    <div class="card">
      <div class="row spread"><h2>${esc(item.key)}</h2><button class="danger small" id="cat-del">Xoá model</button></div>
      <div class="grid">${MAIN_FIELDS.map(([k, label]) => `<label class="field"><span>${label}</span><input data-main="${k}" value="${esc(item[k])}"></label>`).join('')}</div>
    </div>
    <div class="card" id="cat-accs">
      <div class="row spread"><h2>Thiết bị đi kèm (theo thứ tự trong chứng thư)</h2><button class="ghost small" id="acc-add">${icon('plus')} Thêm thiết bị</button></div>
      ${(item.phu_kien || []).length ? pickBar({ extra: '<label class="check pick-extra"><input type="checkbox" data-tem-all aria-label="Có tem: tất cả thiết bị đi kèm"> Có tem: tất cả <span class="muted" data-all-count></span></label>' }) : ''}
      <div id="accs">${(item.phu_kien || []).map((a, i) => accForm(a, i)).join('')}</div>
    </div>`;
}

function accForm(a, i) {
  const fields = a.truong || SHOW_FIELDS.map(([k]) => k);
  return `
    <div class="acc" data-acc="${i}">
      <div class="row spread"><span class="row tight">${pickBox('cat-acc', a.key || `#${i}`, `Chọn thiết bị đi kèm ${a.ten || i + 1}`)}<span class="handle">${icon('grip')} Kéo để sắp xếp</span></span><button class="danger small" data-acc-del="${i}">Xoá</button></div>
      <div class="grid" style="margin-top:6px">
        <label class="field"><span>Tên thiết bị</span><input data-f="ten" value="${esc(a.ten)}"></label>
        <label class="field"><span>Ghi chú trong ngoặc</span><input data-f="ghi_chu" value="${esc(a.ghi_chu)}"></label>
        <label class="field"><span>Số lượng mỗi máy</span><input type="number" min="0" step="any" data-f="sl_moi_may" value="${esc(a.sl_moi_may ?? 1)}"></label>
        <label class="field"><span>Đơn vị tính</span><input data-f="don_vi" value="${esc(a.don_vi)}"></label>
        <label class="field"><span>Dòng thêm (mỗi dòng một ý)</span><textarea data-f="dong_them" style="min-height:38px">${esc((a.dong_them || []).join('\n'))}</textarea></label>
        <label class="check" style="align-self:end"><input type="checkbox" data-f="co_tem" ${a.co_tem ? 'checked' : ''}> Có tem (SN không bắt buộc)</label>
      </div>
      ${a.co_tem ? `
      <div class="grid" style="margin-top:8px">
        <label class="field"><span>Model</span><input data-f="model" value="${esc(a.model)}"></label>
        <label class="field"><span>Hãng</span><input data-f="hang" value="${esc(a.hang)}"></label>
        <label class="field"><span>Nước sản xuất</span><input data-f="nuoc" value="${esc(a.nuoc)}"></label>
        <label class="field"><span>Gợi ý cho AI nhận diện</span><input data-f="nhan_dien" value="${esc(a.nhan_dien)}"></label>
      </div>
      <div class="row" style="margin-top:8px"><span class="small muted">Hiển thị trong chứng thư:</span>
        <label class="check"><input type="checkbox" data-show-every aria-label="Tất cả các trường"> Tất cả</label>
        ${SHOW_FIELDS.map(([k, label]) => `<label class="check"><input type="checkbox" data-show="${k}" ${fields.includes(k) ? 'checked' : ''}> ${label}</label>`).join('')}
      </div>` : ''}
    </div>`;
}

function bindCatalogForm(item) {
  $$('[data-main]').forEach((el) => el.addEventListener('change', () => {
    const k = el.dataset.main;
    const v = el.value.trim();
    if (k === 'key') {
      if (!v || S.catEdit.some((c) => c !== item && c.key === v)) { toast('Mã model trống hoặc bị trùng', true); el.value = item.key; return; }
      item.key = v;
      location.hash = `#/catalog/${encodeURIComponent(v)}`;
      return;
    }
    item[k] = v;
  }));
  $('#cat-del').addEventListener('click', async () => {
    if (!await ask(`Xoá model ${item.key}?`, '<p>Model bị xoá khỏi bản đang sửa; bấm “Lưu danh mục” để áp dụng.</p>', { ok: 'Xoá model', danger: true })) return;
    S.catEdit = S.catEdit.filter((c) => c !== item);
    history.replaceState(null, '', '#/catalog');
    renderCatalog(null);
  });
  item.phu_kien ||= [];
  $('#acc-add').addEventListener('click', () => {
    let n = item.phu_kien.length + 1;
    while (item.phu_kien.some((a) => a.key === `a${n}`)) n++;
    item.phu_kien.push({ key: `a${n}`, ten: '', ghi_chu: '', sl_moi_may: 1, don_vi: 'cái', co_tem: false });
    renderCatalog(item.key);
  });
  $$('.acc').forEach((el) => {
    const a = item.phu_kien[Number(el.dataset.acc)];
    $$('[data-f]', el).forEach((input) => input.addEventListener('change', () => {
      const f = input.dataset.f;
      if (f === 'co_tem') {
        a.co_tem = input.checked;
        a.tem_src = 'user';
        if (a.co_tem && !a.truong) a.truong = SHOW_FIELDS.map(([k]) => k);
        renderCatalog(item.key);
      } else if (f === 'sl_moi_may') a.sl_moi_may = Number(input.value) || 0;
      else if (f === 'dong_them') a.dong_them = input.value.split('\n').map((s) => s.trim()).filter(Boolean);
      else a[f] = input.value.trim();
    }));
    $$('[data-show]', el).forEach((cb) => cb.addEventListener('change', () => {
      a.truong = $$('[data-show]', el).filter((x) => x.checked).map((x) => x.dataset.show);
    }));
  });
  $$('[data-acc-del]').forEach((b) => b.addEventListener('click', () => {
    item.phu_kien.splice(Number(b.dataset.accDel), 1);
    renderCatalog(item.key);
  }));
  if (window.Sortable) {
    Sortable.create($('#accs'), {
      handle: '.handle',
      animation: 150,
      onEnd: (e) => {
        const [moved] = item.phu_kien.splice(e.oldIndex, 1);
        item.phu_kien.splice(e.newIndex, 0, moved);
        renderCatalog(item.key);
      },
        });
  }
}

// ---------------- select several: “Select all / Clear selection”, “Delete selection” ----------------
// Pick lists: a root holds item boxes input.pick[data-pick] and header boxes [data-pick-all] (checked / indeterminate /
// unchecked); the picked ids live in PICK[scope] so they survive re-renders. Property lists (“Has a label”, fields shown): the
// item boxes are the values and one header box sets them all. Only items on screen count: a filter or a closed section
// never lets hidden items be picked, changed or deleted.
const PICK = {};
const picked = (scope) => (PICK[scope] ||= new Set());
const onScreen = (el) => el.getClientRects().length > 0;

const pickBox = (scope, id, label) => `<input type="checkbox" class="pick" data-pick="${esc(id)}" ${picked(scope).has(id) ? 'checked' : ''} aria-label="${esc(label)}">`;
const pickAll = (label) => `<input type="checkbox" class="pick-all" data-pick-all ${label ? `aria-label="${esc(label)}"` : ''}>`;

// cls 'm-only': a table header box covers wide screens, the bar's own box is for the card layout on phones
function pickBar({ all = true, cls = '', extra = '' } = {}) {
  return `<div class="pick-bar" data-pick-bar>
    ${all ? `<label class="check pick-all-wrap ${cls}">${pickAll()}<span data-pick-text>Chọn tất cả</span></label>` : ''}
    <span class="pick-count small" data-pick-count hidden></span>
    <button type="button" class="link-btn small" data-pick-clear hidden>Bỏ chọn</button>
    <button type="button" class="small danger" data-pick-del hidden>Xoá đã chọn</button>${extra}
  </div>`;
}

function bulkNames(names, max = 8) {
  return `<ul class="bulk-names">${names.slice(0, max).map((n) => `<li>${esc(n)}</li>`).join('')}${names.length > max ? `<li class="muted">… và ${names.length - max} mục khác</li>` : ''}</ul>`;
}

// opts.what(ids) -> { title, names, note, ok } for the one confirmation; opts.run(ids) deletes and re-renders
function bindPick(root, scope, opts) {
  if (!root) return;
  root.dataset.pickRoot = scope;
  root._pick = opts;
  const sync = () => {
    const set = picked(root.dataset.pickRoot);
    const boxes = $$('input.pick', root);
    const vis = boxes.filter(onScreen);
    const ids = new Set(vis.map((b) => b.dataset.pick));
    for (const id of [...set]) if (!ids.has(id)) set.delete(id);
    for (const b of boxes) {
      b.checked = set.has(b.dataset.pick);
      b.closest('tr, .thumb, .tray-card, .pick-row, .acc')?.classList.toggle('picked', b.checked);
    }
    const n = set.size;
    for (const h of $$('[data-pick-all]', root)) {
      h.checked = n > 0 && n === vis.length;
      h.indeterminate = n > 0 && n < vis.length;
      h.disabled = !boxes.length;
    }
    $$('[data-pick-text]', root).forEach((t) => { t.textContent = `Chọn tất cả${vis.length ? ` (${vis.length})` : ''}`; });
    $$('[data-pick-count]', root).forEach((c) => { c.hidden = !n; c.textContent = `Đã chọn ${n}/${vis.length}`; });
    $$('[data-pick-clear]', root).forEach((b) => { b.hidden = !n; });
    $$('[data-pick-del]', root).forEach((b) => { b.hidden = !n; b.textContent = `Xoá đã chọn (${n})`; });
    $$('[data-pick-bar]', root).forEach((b) => b.classList.toggle('on', n > 0));
    root.classList.toggle('picking', n > 0);
    return { n, total: vis.length };
  };
  root._pickSync = sync;
  sync();
  if (root._pickBound) return;
  root._pickBound = true;
  let last = null;
  const tell = () => { const { n, total } = sync(); announce(n ? `Đã chọn ${n} trên ${total}` : 'Đã bỏ chọn tất cả'); };
  const setAll = (on) => {
    const set = picked(root.dataset.pickRoot);
    set.clear();
    if (on) $$('input.pick', root).filter(onScreen).forEach((b) => set.add(b.dataset.pick));
    tell();
  };
  root.addEventListener('click', async (e) => {
    const t = e.target;
    const set = picked(root.dataset.pickRoot);
    if (t.matches?.('input.pick')) {
      const vis = $$('input.pick', root).filter(onScreen);
      const i = vis.indexOf(t), j = vis.findIndex((b) => b.dataset.pick === last);
      for (const b of e.shiftKey && j >= 0 ? vis.slice(Math.min(i, j), Math.max(i, j) + 1) : [t]) t.checked ? set.add(b.dataset.pick) : set.delete(b.dataset.pick);
      last = t.dataset.pick;
      tell();
    } else if (t.matches?.('[data-pick-all]')) {
      setAll(t.checked);
    } else if (t.closest?.('[data-pick-clear]')) {
      setAll(false);
      $$('[data-pick-all]', root).find(onScreen)?.focus();
    } else if (t.closest?.('[data-pick-del]')) {
      const ids = $$('input.pick', root).filter((b) => onScreen(b) && set.has(b.dataset.pick)).map((b) => b.dataset.pick);
      if (!ids.length) return;
      const { title, names, note = '', ok } = root._pick.what(ids);
      if (!await ask(title, bulkNames(names) + note, { ok, danger: true })) return;
      const scope = root.dataset.pickRoot;
      set.clear();
      await withBusy(t.closest('[data-pick-del]'), 'Đang xoá…', () => root._pick.run(ids));
      setTimeout(() => {
        const r = $(`[data-pick-root="${CSS.escape(scope)}"]`);
        r?._pickSync?.();
        (r && $$('[data-pick-all]', r).find(onScreen))?.focus();
      }, 60);
    }
  });
  root.addEventListener('keydown', (e) => {
    if (!e.target.matches?.('input.pick, [data-pick-all]')) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') { e.preventDefault(); setAll(true); }
    else if (e.key === 'Escape' && picked(root.dataset.pickRoot).size) { e.preventDefault(); e.stopPropagation(); setAll(false); }
  });
  root.addEventListener('toggle', () => root._pickSync(), true);
}

// one header box over property boxes (“Has a label”…): all / some / none on screen, and sets them all at once via apply(changed, on)
function bindAllBox(header, boxes, apply, countEl = null) {
  if (!header) return;
  const vis = () => boxes().filter((b) => onScreen(b) && !b.disabled);
  const sync = () => {
    const v = vis();
    const n = v.filter((b) => b.checked).length;
    header.checked = v.length > 0 && n === v.length;
    header.indeterminate = n > 0 && n < v.length;
    header.disabled = !boxes().length;
    if (countEl) countEl.textContent = v.length ? `${n}/${v.length}` : '';
  };
  header.addEventListener('change', () => {
    const on = header.checked;
    const changed = vis().filter((b) => b.checked !== on);
    if (changed.length) apply(changed, on);
    if (header.isConnected) sync();
  });
  boxes().forEach((b) => b.addEventListener('change', sync));
  header.closest('details')?.addEventListener('toggle', sync);
  sync();
}

// a repaint (polling) replaces the thumbs: put the keyboard focus back on the same box / photo
function keepFocus(root) {
  const a = document.activeElement;
  if (!a || !root.contains(a)) return () => {};
  const sel = a.dataset.pick ? `input.pick[data-pick="${CSS.escape(a.dataset.pick)}"]` : a.matches('[data-pick-all]') ? '[data-pick-all]' : a.dataset.img ? `[data-img="${CSS.escape(a.dataset.img)}"]` : '';
  return () => { if (sel && !root.contains(document.activeElement)) $(sel, root)?.focus({ preventScroll: true }); };
}

function pickCertList(certs) {
  bindPick($('#cert-card'), 'certs', {
    what: (ids) => {
      const exported = ids.filter((id) => certs.find((c) => c.id === id)?.status === 'exported').length;
      return {
        title: `Xoá ${ids.length} chứng thư?`, ok: `Xoá ${ids.length} chứng thư`,
        names: ids.map((id) => $(`[data-cert="${CSS.escape(id)}"] .cert-name`)?.textContent.trim() || id),
        note: `${exported ? `<p><b>Trong đó ${exported} chứng thư đã xuất.</b> File Word đã tải về không bị ảnh hưởng.</p>` : ''}<p>Toàn bộ ảnh đã tải lên của các chứng thư này cũng bị xoá. <b>Không hoàn tác được.</b></p>`,
      };
    },
    run: async (ids) => {
      let failed = 0;
      await mapLimit(ids, 3, (id) => api(`/api/certs/${id}`, { method: 'DELETE' }).catch(() => { failed++; }));
      toast(failed ? `Đã xoá ${ids.length - failed} chứng thư · ${failed} chứng thư xoá lỗi` : `Đã xoá ${ids.length} chứng thư`, !!failed);
      await renderList();
    },
  });
}

const PICK_IMAGES = {
  what: (ids) => {
    const imgs = ids.map((id) => S.images.find((i) => i.id === id)).filter(Boolean);
    const reading = imgs.filter((i) => i.status === 'pending' || i.status === 'analyzing').length;
    const used = imgs.filter((i) => S.cert.data.chips[S.cert.data.placed[i.id]]).length;
    return {
      title: `Xoá ${imgs.length} ảnh?`, ok: `Xoá ${imgs.length} ảnh`, names: imgs.map((i) => i.filename || 'Ảnh không tên'),
      note: `<p>Ảnh bị xoá khỏi server${used ? ` và khỏi bảng tem (${used} ảnh đang dùng cho tem trong bảng)` : ''}.${reading ? ` <b>${reading} ảnh AI đang đọc</b> sẽ dừng đọc.` : ''} Không hoàn tác được.</p>`,
    };
  },
  run: async (ids) => {
    const certId = S.cert.id;
    const imgs = S.images.filter((i) => ids.includes(i.id));
    try {
      await api(`/api/certs/${certId}/images/delete`, { method: 'POST', json: { ids } });
    } catch (e) {
      return toast(`Xoá ảnh thất bại: ${e.message}`, true);
    }
    if (S.cert?.id !== certId) return;
    const gone = new Set(ids);
    UP.origQueue = UP.origQueue.filter((j) => !gone.has(j.id));
    S.images = S.images.filter((i) => !gone.has(i.id));
    ids.forEach((id) => forgetImage(id));
    save();
    for (const img of imgs) paintUnit(img.group_id, img.unit);
    updateBar();
    if (S.step === 3) renderReview();
    toast(`Đã xoá ${imgs.length} ảnh`);
  },
};

function pickConfig(g, card) {
  const box = $('[data-config]', card);
  if (!box) return;
  bindAllBox($('[data-tem-all]', box), () => $$('input[data-tem]', box), (boxes, on) => {
    const snap = snapshotCert();
    for (const b of boxes) {
      const acc = g.item.phu_kien[Number(b.dataset.tem)];
      acc.co_tem = on;
      acc.tem_src = 'user';
      if (on) acc.truong ||= [...TEM_FIELDS];
    }
    ensureCells(g);
    save();
    renderGroups();
    $(`[data-group="${g.id}"] [data-tem-all]`)?.focus();
    undoable(`Đã ${on ? 'bật' : 'tắt'} có tem cho ${boxes.length} thiết bị`, snap, renderGroups);
  });
  bindPick(box, `acc:${g.id}`, {
    what: (keys) => {
      const accs = keys.map((k) => g.item.phu_kien.find((a) => a.key === k)).filter(Boolean);
      const chips = accs.reduce((n, a) => n + (g.cells[a.key] || []).flat().filter((id) => S.cert.data.chips[id]).length, 0);
      return {
        title: `Xoá ${accs.length} dòng khỏi chứng thư?`, ok: `Xoá ${accs.length} dòng`, names: accs.map((a) => accName(a) || 'mục phụ'),
        note: `${chips ? `<p>${chips} tem của các dòng này sẽ chuyển xuống “Tem chưa xếp”.</p>` : ''}<p>Có thể hoàn tác ngay sau đó.</p>`,
      };
    },
    run: (keys) => {
      const snap = snapshotCert();
      g.item.phu_kien = g.item.phu_kien.filter((a) => !keys.includes(a.key));
      for (const k of keys) delete g.overrides?.[k];
      ensureCells(g);
      save();
      renderGroups();
      undoable(`Đã xoá ${keys.length} dòng khỏi chứng thư`, snap, renderGroups);
    },
  });
}

function pickTemMap(g, card) {
  const map = $('.tem-map', card);
  if (!map) return;
  bindAllBox($('[data-tem-all]', map), () => $$('input[data-tem]', map), (boxes, on) => {
    const snap = snapshotCert();
    for (const b of boxes) {
      const acc = g.item.phu_kien.find((a) => a.key === b.dataset.tem);
      if (!acc) continue;
      Object.assign(acc, { co_tem: on, tem_src: 'user' });
      delete acc.autoTem;
      delete acc.temNo;
      if (on) acc.truong ||= [...TEM_FIELDS];
    }
    ensureCells(g);
    save();
    renderReview();
    const m = $(`[data-review="${g.id}"] .tem-map`);
    if (m) { m.open = true; $('[data-tem-all]', m)?.focus(); }
    undoable(`Đã ${on ? 'bật' : 'tắt'} ghi tem cho ${boxes.length} thiết bị`, snap);
  });
}

function pickTray(g, card) {
  bindPick($('[data-tray-section]', card), `tray:${g.id}`, {
    what: (ids) => ({
      title: `Xoá ${ids.length} tem chưa xếp?`, ok: `Xoá ${ids.length} tem`, names: ids.map((id) => labelTitle(S.cert.data.chips[id] || {})),
      note: '<p>Ảnh của các tem này chuyển xuống “Đã bỏ”, không bị xoá khỏi server. Có thể hoàn tác ngay sau đó.</p>',
    }),
    run: (ids) => {
      const snap = snapshotCert();
      for (const id of ids) quickDeleteChip(g, id, true);
      save();
      renderReview();
      undoable(`Đã xoá ${ids.length} tem (ảnh chuyển xuống “Đã bỏ”)`, snap);
    },
  });
}

function pickOutline(box) {
  for (const sec of $$('.ol-group', box)) {
    const g = S.cert.data.groups.find((x) => x.id === sec.dataset.og);
    const boxes = () => $$('.ol-acc input[data-a="co_tem"]', sec);
    if (!g?.item || !boxes().length) continue;
    const bar = document.createElement('span');
    bar.className = 'ol-bulk small';
    bar.innerHTML = `<label class="check"><input type="checkbox" data-tem-all aria-label="Có tem: tất cả mục phụ của mục ${esc($('.ol-stt', sec)?.textContent || '')}"> Có tem: tất cả</label><span class="muted" data-all-count></span>`;
    // phones: on the “+ Add a child row” line, so the rows never move under the sticky action bar
    if (matchMedia('(max-width: 760px)').matches) sec.append(bar);
    else $('.ol-meta', sec).append(bar);
    bindAllBox($('[data-tem-all]', bar), boxes, (list, on) => {
      olMutate(`Đã ${on ? 'bật' : 'tắt'} có tem cho ${list.length} mục phụ`, () => {
        for (const b of list) {
          const a = g.item.phu_kien.find((x) => x.key === b.closest('[data-acc]').dataset.acc);
          if (!a) continue;
          Object.assign(a, { co_tem: on, tem_src: 'user' });
          if (on) {
            a.truong ||= TEM_FIELDS.slice();
            if (a._doc) { Object.assign(a, a._doc); delete a._doc; }
          }
        }
      });
      $(`[data-og="${g.id}"] [data-tem-all]`, box)?.focus();
    }, $('[data-all-count]', bar));
  }
}

function pickCatalog(item) {
  bindPick($('#cat-models'), 'models', {
    what: (keys) => ({
      title: `Xoá ${keys.length} model?`, ok: `Xoá ${keys.length} model`,
      names: keys.map((k) => { const c = S.catEdit.find((x) => x.key === k); return c?.ten_hang ? `${k} · ${c.ten_hang}` : k; }),
      note: '<p>Các model bị xoá khỏi bản đang sửa; bấm “Lưu danh mục” để áp dụng.</p>',
    }),
    run: (keys) => {
      const before = S.catEdit;
      const after = S.catEdit = before.filter((c) => !keys.includes(c.key));
      if (keys.includes(S.catKey)) history.replaceState(null, '', '#/catalog');
      renderCatalog(keys.includes(S.catKey) ? null : S.catKey);
      toast(`Đã xoá ${keys.length} model khỏi bản đang sửa – bấm “Lưu danh mục” để áp dụng`, false, {
        label: 'Hoàn tác', run: () => { if (S.catEdit === after) { S.catEdit = before; renderCatalog(S.catKey); } },
      });
    },
  });
  if (!item) return;
  const accKey = (a, i) => a.key || `#${i}`;
  bindPick($('#cat-accs'), 'cat-acc', {
    what: (ids) => ({
      title: `Xoá ${ids.length} thiết bị đi kèm của ${item.key}?`, ok: `Xoá ${ids.length} thiết bị`,
      names: item.phu_kien.filter((a, i) => ids.includes(accKey(a, i))).map((a) => a.ten || '(chưa có tên)'),
      note: '<p>Bị xoá khỏi bản đang sửa; bấm “Lưu danh mục” để áp dụng.</p>',
    }),
    run: (ids) => {
      const before = item.phu_kien;
      const after = item.phu_kien = before.filter((a, i) => !ids.includes(accKey(a, i)));
      renderCatalog(item.key);
      toast(`Đã xoá ${ids.length} thiết bị đi kèm khỏi bản đang sửa`, false, {
        label: 'Hoàn tác', run: () => { if (item.phu_kien === after) { item.phu_kien = before; renderCatalog(item.key); } },
      });
    },
  });
  bindAllBox($('#cat-accs [data-tem-all]'), () => $$('#accs .acc input[data-f="co_tem"]'), (boxes, on) => {
    for (const b of boxes) {
      const a = item.phu_kien[Number(b.closest('.acc').dataset.acc)];
      Object.assign(a, { co_tem: on, tem_src: 'user' });
      if (on && !a.truong) a.truong = SHOW_FIELDS.map(([k]) => k);
    }
    renderCatalog(item.key);
    $('#cat-accs [data-tem-all]')?.focus();
  }, $('#cat-accs [data-all-count]'));
  for (const el of $$('#accs .acc')) {
    const a = item.phu_kien[Number(el.dataset.acc)];
    bindAllBox($('[data-show-every]', el), () => $$('[data-show]', el), (boxes, on) => {
      boxes.forEach((b) => { b.checked = on; });
      a.truong = $$('[data-show]', el).filter((x) => x.checked).map((x) => x.dataset.show);
    });
  }
}

// ---------------- training data on the user's PC ----------------
// Label + SN crops and the confirmed text go to a folder the user picks (File System Access API, Chrome / Edge) or stay in
// IndexedDB until downloaded as a .zip. The server keeps none of it. Upload copies wait in IndexedDB until cropped or
// TRAIN_COPY_DAYS old. Folder layout (also read by scripts/train_mark.py): crops/<date>/<image>_label.jpg|_sn.jpg,
// labels.jsonl (one line per untrained field), index.json {entries: {<image>: {date, at, files, bytes, trained, lines}}, stats}.

const TRAIN_CAP = 2 ** 30;
const TRAIN_COPY_DAYS = 14;
const TRAIN = { db: null, ready: null, mode: '', dir: null, cap: TRAIN_CAP, folderBytes: 0, folderCount: 0, warned: false, asked: false, chain: Promise.resolve() };

function trainDb() {
  return (TRAIN.db ||= new Promise((resolve, reject) => {
    const req = indexedDB.open('gskt-train', 1);
    req.onupgradeneeded = () => { for (const s of ['copies', 'crops', 'kv']) req.result.createObjectStore(s); };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  }));
}
async function idb(store, mode, fn) {
  const db = await trainDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(store, mode);
    const req = fn(tx.objectStore(store));
    tx.oncomplete = () => resolve(req?.result);
    tx.onerror = tx.onabort = () => reject(tx.error);
  });
}
const idbGet = (store, key) => idb(store, 'readonly', (s) => s.get(key));
const idbPut = (store, key, value) => idb(store, 'readwrite', (s) => s.put(value, key));
const idbDel = (store, key) => idb(store, 'readwrite', (s) => s.delete(key));
const idbAll = (store) => idb(store, 'readonly', (s) => s.getAll());

const trainLocked = (fn) => (navigator.locks ? navigator.locks.request('gskt-train', fn) : (TRAIN.chain = TRAIN.chain.catch(() => {}).then(fn)));
const trainToday = () => { const t = new Date(); return `${t.getFullYear()}-${pad2(t.getMonth() + 1)}-${pad2(t.getDate())}`; };
function trainSize(bytes) {
  if (bytes >= 2 ** 30) return `${(bytes / 2 ** 30).toLocaleString('vi-VN', { maximumFractionDigits: 1 })} GB`;
  if (bytes > 0 && bytes < 1048576) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1048576).toLocaleString('vi-VN', { maximumFractionDigits: bytes < 10 * 1048576 ? 1 : 0 })} MB`;
}

async function trainInit() {
  if (!window.indexedDB) return;
  const set = (await idbGet('kv', 'settings')) || {};
  TRAIN.mode = set.mode || '';
  TRAIN.cap = set.cap || TRAIN_CAP;
  TRAIN.dir = TRAIN.mode === 'folder' ? (await idbGet('kv', 'dir')) || null : null;
  await trainSweep();
}
TRAIN.ready = trainInit().catch(() => {});

async function trainSettings(patch) {
  Object.assign(TRAIN, patch);
  await idbPut('kv', 'settings', { mode: TRAIN.mode, cap: TRAIN.cap });
}

async function trainSweep() {
  const cutoff = Date.now() - TRAIN_COPY_DAYS * 86400000;
  const old = (await idbAll('copies')).filter((c) => !(c.at > cutoff));
  for (const c of old) await idbDel('copies', c.key);
  return old.length;
}

// upload: keep the compressed copy the server read, so crops match the AI's boxes
async function trainKeep(certId, imageId, blob) {
  await TRAIN.ready;
  if (!TRAIN.mode || !blob) return;
  const key = `${certId}/${imageId}`;
  await idbPut('copies', key, { key, cert: certId, image: imageId, blob, size: blob.size, at: Date.now() }).catch(() => {});
}

async function trainPermission(ask) {
  if (!TRAIN.dir) return false;
  const opts = { mode: 'readwrite' };
  try {
    if (await TRAIN.dir.queryPermission(opts) === 'granted') return true;
    return ask && await TRAIN.dir.requestPermission(opts) === 'granted';
  } catch (_) {
    return false;
  }
}

async function trainFile(path, create = false) {
  const parts = path.split('/');
  let dir = TRAIN.dir;
  for (const p of parts.slice(0, -1)) dir = await dir.getDirectoryHandle(p, { create });
  return dir.getFileHandle(parts[parts.length - 1], { create });
}
async function trainWrite(path, data) {
  const w = await (await trainFile(path, true)).createWritable();
  await w.write(data);
  await w.close();
}
async function trainRemove(path) {
  const parts = path.split('/');
  try {
    let dir = TRAIN.dir;
    for (const p of parts.slice(0, -1)) dir = await dir.getDirectoryHandle(p);
    await dir.removeEntry(parts[parts.length - 1]);
  } catch (_) { /* already gone */ }
}

async function trainIndex() {
  let idx = {};
  try { idx = JSON.parse(await (await (await trainFile('index.json')).getFile()).text()); } catch (_) { /* new folder */ }
  const index = { version: 1, ...idx, entries: idx.entries || {}, stats: idx.stats || {} };
  const open = Object.values(index.entries).filter((e) => !e.trained);
  TRAIN.folderBytes = open.reduce((n, e) => n + (e.bytes || 0), 0);
  TRAIN.folderCount = open.length;
  return index;
}
async function trainSaveIndex(index) {
  Object.assign(index, { cap_bytes: TRAIN.cap, updated_at: new Date().toISOString() });
  await trainWrite('index.json', JSON.stringify(index));
  const lines = Object.values(index.entries).filter((e) => !e.trained).flatMap((e) => e.lines || []);
  await trainWrite('labels.jsonl', lines.map((l) => JSON.stringify(l)).join('\n') + (lines.length ? '\n' : ''));
  const open = Object.values(index.entries).filter((e) => !e.trained);
  TRAIN.folderBytes = open.reduce((n, e) => n + (e.bytes || 0), 0);
  TRAIN.folderCount = open.length;
}

async function trainUsage() {
  const staged = await idbAll('crops');
  const folder = TRAIN.mode === 'folder' ? { bytes: TRAIN.folderBytes, count: TRAIN.folderCount } : { bytes: 0, count: 0 };
  return { bytes: folder.bytes + staged.reduce((n, r) => n + r.bytes, 0), count: folder.count + staged.length, staged: staged.length };
}

// (chip, image) pairs worth a crop: a label photo the AI read and, for a multi-SN label, the chip holds its first SN
function trainPairs(chips) {
  const d = S.cert.data;
  const out = [];
  const seen = new Set();
  for (const chip of chips) {
    if (!chip?.sn) continue;
    for (const id of chip.images || []) {
      const img = S.images.find((x) => x.id === id);
      if (!img?.ai || (img.ai.photo !== 'tem' && !img.ai.kind_ai) || seen.has(id)) continue;
      if (img.ai.sn_list?.length > 1 && d.placed[id] !== chip.id) continue;
      seen.add(id);
      out.push({ chip, img });
    }
  }
  return out;
}

function trainLines({ chip, img }, ctx, date, files) {
  const ai = img.ai || {};
  const base = { file: files.label, label_file: files.label, crop: ai.boxes?.label ? 'ai_box' : 'full', maker: chip.maker || ai.maker || '', model: chip.model || ai.model || '', product: ai.product || '',
    kind: chip.kind || ai.kind || '', cert: ctx.cert, cert_date: ctx.date, date, trained: false };
  const line = (field, aiValue, final, file) => ({ id: `${img.id}:${field}`, image: img.id, field, ai_value: aiValue, final_value: final, corrected: aiValue !== final, ...base, file });
  const out = [line('sn', ai.sn || '', chip.sn, files.sn || files.label)];
  if (files.label && (ai.model || chip.model)) out.push(line('model', ai.model || '', chip.model || '', files.label));
  return out;
}

async function trainCrop(bmp, box, maxSide) {
  const [x0, y0, x1, y1] = box;
  const sx = Math.max(0, Math.floor(x0 * bmp.width)), sy = Math.max(0, Math.floor(y0 * bmp.height));
  const sw = Math.min(bmp.width - sx, Math.ceil((x1 - x0) * bmp.width)), sh = Math.min(bmp.height - sy, Math.ceil((y1 - y0) * bmp.height));
  if (sw < 4 || sh < 4) return null;
  const scale = Math.min(1, maxSide / Math.max(sw, sh));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(sw * scale));
  canvas.height = Math.max(1, Math.round(sh * scale));
  canvas.getContext('2d').drawImage(bmp, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
  return new Promise((res) => canvas.toBlob(res, 'image/jpeg', 0.9));
}

async function trainCropRecord(copy, pair, ctx) {
  const boxes = pair.img.ai.boxes || {};
  let bmp;
  try { bmp = await createImageBitmap(copy.blob); } catch (_) { return null; }
  try {
    const label = await trainCrop(bmp, boxes.label || [0, 0, 1, 1], boxes.label ? 1280 : 1600);
    const sn = boxes.sn && pair.img.ai.sn && looseSn(boxes.sn_text) === looseSn(pair.img.ai.sn) ? await trainCrop(bmp, boxes.sn, 1000) : null;
    if (!label && !sn) return null;
    const date = trainToday();
    const id = pair.img.id;
    const files = { label: label ? `crops/${date}/${id}_label.jpg` : '', sn: sn ? `crops/${date}/${id}_sn.jpg` : '' };
    return { id, date, at: Date.now(), label, sn, files, bytes: (label?.size || 0) + (sn?.size || 0), lines: trainLines(pair, ctx, date, files) };
  } finally {
    bmp.close();
  }
}

// confirmed / exported chips -> crops (staged in IndexedDB, then written to the folder); known images only get their text updated
async function trainCollect(pairs, quiet = false) {
  if (!S.cert || !pairs.length) return;
  const ctx = { certId: S.cert.id, cert: S.cert.data.info?.so || S.cert.id, date: S.cert.data.info?.ngay || '' };
  await TRAIN.ready;
  if (!TRAIN.mode) return;
  const writable = TRAIN.mode === 'folder' && await trainPermission(false);
  const res = await trainLocked(async () => {
    const index = writable ? await trainIndex() : null;
    let { bytes } = await trainUsage();
    let added = 0, full = false, touchedIndex = false;
    for (const pair of pairs) {
      const id = pair.img.id;
      const staged = await idbGet('crops', id);
      const entry = index?.entries[id];
      if (staged || entry) {
        const known = staged || entry;
        const lines = trainLines(pair, ctx, known.date, staged ? staged.files : { label: entry.files.find((f) => f.endsWith('_label.jpg')) || '', sn: entry.files.find((f) => f.endsWith('_sn.jpg')) || '' });
        if (JSON.stringify(lines) === JSON.stringify(known.lines)) continue;
        known.lines = lines;
        if (staged) await idbPut('crops', id, staged);
        else touchedIndex = true;
        continue;
      }
      if (bytes >= TRAIN.cap) { full = true; continue; }
      const copy = await idbGet('copies', `${ctx.certId}/${id}`);
      if (!copy) continue;
      const rec = await trainCropRecord(copy, pair, ctx);
      if (!rec) continue;
      if (bytes + rec.bytes > TRAIN.cap) { full = true; continue; }
      await idbPut('crops', id, rec);
      await idbDel('copies', copy.key);
      bytes += rec.bytes;
      added++;
    }
    if (touchedIndex) await trainSaveIndex(index);
    return { added, full, bytes };
  });
  if (res.full && !TRAIN.warned) {
    TRAIN.warned = true;
    toast(`Dữ liệu train đã đầy (${trainSize(res.bytes)} / ${trainSize(TRAIN.cap)}) – đã ngừng lưu ảnh mới. Train xong rồi bấm “Đã train xong”, hoặc tăng giới hạn ở trang Dữ liệu train.`, true);
  }
  const written = TRAIN.mode === 'folder' ? await trainFlush(false) : 0;
  if (quiet || res.full || !res.added) return;
  if (TRAIN.mode === 'folder' && written) toast(`Đã lưu ${written} ảnh train vào thư mục “${TRAIN.dir.name}”`);
  else if (TRAIN.mode === 'zip') toast(`Đã giữ ${res.added} ảnh train trong trình duyệt – vào “Dữ liệu train” để tải .zip`);
}

function trainCollectCert() {
  const d = S.cert.data;
  const chips = d.groups.flatMap((g) => Object.values(g.cells || {}).flat(2)).map((id) => d.chips[id]).filter(Boolean);
  return trainCollect(trainPairs(chips)).catch(() => {});
}

// staged crops -> the folder (needs write permission; without a user gesture we can only ask through a toast button)
async function trainFlush(ask) {
  if (TRAIN.mode !== 'folder' || !TRAIN.dir) return 0;
  if (!await trainPermission(ask)) {
    if (!ask && !TRAIN.asked && (await idbAll('crops')).length) {
      TRAIN.asked = true;
      toast(`Cần cho phép ghi vào thư mục “${TRAIN.dir.name}” để lưu dữ liệu train`, false, {
        label: 'Cho phép', run: () => trainFlush(true).then((n) => n && toast(`Đã lưu ${n} ảnh train vào thư mục “${TRAIN.dir.name}”`)),
      });
    }
    return 0;
  }
  return trainLocked(async () => {
    const staged = await idbAll('crops');
    if (!staged.length) return 0;
    const index = await trainIndex();
    for (const rec of staged) {
      if (rec.label) await trainWrite(rec.files.label, rec.label);
      if (rec.sn) await trainWrite(rec.files.sn, rec.sn);
      index.entries[rec.id] = { date: rec.date, at: rec.at, files: [rec.files.label, rec.files.sn].filter(Boolean), bytes: rec.bytes, trained: false, lines: rec.lines };
    }
    await trainSaveIndex(index);
    for (const rec of staged) await idbDel('crops', rec.id);
    return staged.length;
  });
}

function trainAddStats(stats, lines) {
  stats.trained = (stats.trained || 0) + 1;
  for (const l of lines || []) {
    const f = ((stats.fields ||= {})[l.field] ||= { n: 0, corrected: 0 });
    f.n++;
    if (l.ai_value === l.final_value) continue;
    f.corrected++;
    const conf = (stats.confusions ||= {});
    if (l.ai_value && l.ai_value.length === (l.final_value || '').length) {
      for (let i = 0; i < l.ai_value.length; i++) if (l.ai_value[i] !== l.final_value[i]) conf[`${l.ai_value[i]}→${l.final_value[i]}`] = (conf[`${l.ai_value[i]}→${l.final_value[i]}`] || 0) + 1;
    } else conf[l.ai_value ? 'độ dài khác' : 'AI bỏ sót'] = (conf[l.ai_value ? 'độ dài khác' : 'AI bỏ sót'] || 0) + 1;
  }
}

// crops of trained entries are deleted; only counters stay in index.stats. Untrained crops are never deleted.
async function trainPurgeTrained(index) {
  let files = 0;
  for (const [id, e] of Object.entries(index.entries)) {
    if (!e.trained) continue;
    for (const f of e.files || []) { await trainRemove(f); files++; }
    trainAddStats(index.stats, e.lines);
    delete index.entries[id];
  }
  try {
    const crops = await TRAIN.dir.getDirectoryHandle('crops');
    const used = new Set(Object.values(index.entries).map((e) => e.date));
    for await (const [name, h] of crops.entries()) {
      if (h.kind !== 'directory' || used.has(name)) continue;
      let empty = true;
      for await (const _ of h.keys()) { empty = false; break; }
      if (empty) await crops.removeEntry(name);
    }
  } catch (_) { /* no crops folder yet */ }
  return files;
}

async function trainMarkTrained(until) {
  return trainLocked(async () => {
    const index = await trainIndex();
    let n = 0;
    for (const e of Object.values(index.entries)) if (!e.trained && e.date <= until) { e.trained = true; n++; }
    await trainPurgeTrained(index);
    index.stats.last_trained = new Date().toISOString();
    await trainSaveIndex(index);
    return n;
  });
}

async function trainCleanup() {
  const copies = await trainSweep();
  let files = 0;
  if (TRAIN.mode === 'folder' && await trainPermission(true)) {
    files = await trainLocked(async () => {
      const index = await trainIndex();
      const n = await trainPurgeTrained(index);
      await trainSaveIndex(index);
      return n;
    });
  }
  return { copies, files };
}

const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; }
  return t;
})();
function crc32(bytes) {
  let c = 0xffffffff;
  for (let i = 0; i < bytes.length; i++) c = CRC_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

// store-only zip (no compression: the members are JPEGs), UTF-8 names, no zip64 (stays far below 4 GB with the size cap)
async function makeZip(files) {
  const enc = new TextEncoder();
  const now = new Date();
  const time = (now.getHours() << 11) | (now.getMinutes() << 5) | (now.getSeconds() >> 1);
  const day = ((now.getFullYear() - 1980) << 9) | ((now.getMonth() + 1) << 5) | now.getDate();
  const parts = [], central = [];
  let offset = 0;
  for (const f of files) {
    const data = typeof f.data === 'string' ? new Blob([enc.encode(f.data)]) : f.data;
    const crc = crc32(new Uint8Array(await data.arrayBuffer()));
    const name = enc.encode(f.name);
    const head = new DataView(new ArrayBuffer(30));
    const cen = new DataView(new ArrayBuffer(46));
    head.setUint32(0, 0x04034b50, true);
    cen.setUint32(0, 0x02014b50, true);
    cen.setUint16(4, 20, true);
    for (const [v, at] of [[head, 4], [cen, 6]]) {
      v.setUint16(at, 20, true);
      v.setUint16(at + 2, 0x0800, true);
      v.setUint16(at + 6, time, true);
      v.setUint16(at + 8, day, true);
      v.setUint32(at + 10, crc, true);
      v.setUint32(at + 14, data.size, true);
      v.setUint32(at + 18, data.size, true);
      v.setUint16(at + 22, name.length, true);
    }
    cen.setUint32(42, offset, true);
    parts.push(head, name, data);
    central.push(cen, name);
    offset += 30 + name.length + data.size;
  }
  const size = central.reduce((n, p) => n + p.byteLength, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, files.length, true);
  end.setUint16(10, files.length, true);
  end.setUint32(12, size, true);
  end.setUint32(16, offset, true);
  return new Blob([...parts, ...central, end], { type: 'application/zip' });
}

// zip of the crops waiting in the browser; once handed to the download they leave IndexedDB
async function trainZip() {
  return trainLocked(async () => {
    const staged = await idbAll('crops');
    if (!staged.length) return 0;
    const t = new Date();
    const stamp = `${trainToday().replace(/-/g, '')}-${pad2(t.getHours())}${pad2(t.getMinutes())}${pad2(t.getSeconds())}`;
    const files = [];
    for (const rec of staged) {
      if (rec.label) files.push({ name: rec.files.label, data: rec.label });
      if (rec.sn) files.push({ name: rec.files.sn, data: rec.sn });
    }
    files.push({ name: `labels-${stamp}.jsonl`, data: staged.flatMap((r) => r.lines).map((l) => JSON.stringify(l)).join('\n') + '\n' });
    const url = URL.createObjectURL(await makeZip(files));
    Object.assign(document.createElement('a'), { href: url, download: `gskt-train-${stamp}.zip` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    for (const rec of staged) await idbDel('crops', rec.id);
    return staged.length;
  });
}

async function renderTrain() {
  await TRAIN.ready;
  const fsOk = 'showDirectoryPicker' in window;
  const perm = TRAIN.mode === 'folder' && TRAIN.dir ? await trainPermission(false) : false;
  const index = perm ? await trainIndex().catch(() => null) : null;
  const u = await trainUsage();
  const copies = await idbAll('copies');
  const copyBytes = copies.reduce((n, c) => n + (c.size || 0), 0);
  const stats = index?.stats || {};
  const conf = Object.entries(stats.confusions || {}).sort((a, b) => b[1] - a[1]).slice(0, 8);
  const pct = Math.min(100, (100 * u.bytes) / TRAIN.cap);
  const where = TRAIN.mode === 'folder' && TRAIN.dir
    ? `<span class="badge success">${icon('check')} Thư mục</span> <b>${esc(TRAIN.dir.name)}</b> ${perm ? '' : '<span class="badge warning">Chưa cho phép ghi</span>'}`
    : TRAIN.mode === 'zip' ? '<span class="badge info">Lưu trong trình duyệt</span> <span class="small muted">tải .zip để chép về máy</span>'
      : '<span class="badge neutral">Chưa bật</span>';
  if (location.hash.replace(/^#\/?/, '').split('/')[0] !== 'train') return;
  $('#app').innerHTML = `
    <div class="page-head"><h1>Dữ liệu train</h1></div>
    <div class="card">
      <h2>Nơi lưu trên máy bạn</h2>
      <p class="small muted">Khi bạn bấm “Lưu” ở một tem hoặc xuất chứng thư, ảnh cắt vùng tem và vùng SN cùng chữ đã xác nhận được lưu trên máy này để train AI đọc tem (nhất là 0/O). Server không giữ các ảnh này.</p>
      <p id="train-where">${where}</p>
      <div class="row">
        ${fsOk ? `<button type="button" id="train-pick">${TRAIN.mode === 'folder' ? 'Đổi thư mục…' : 'Chọn thư mục…'}</button>` : ''}
        ${TRAIN.mode === 'folder' && TRAIN.dir && !perm ? '<button type="button" id="train-perm">Cho phép ghi vào thư mục</button>' : ''}
        ${TRAIN.mode !== 'zip' ? '<button type="button" class="ghost" id="train-zipmode">Lưu trong trình duyệt, tải .zip</button>' : ''}
        ${TRAIN.mode ? `<button type="button" class="ghost" id="train-off">${TRAIN.mode === 'folder' ? 'Bỏ thư mục, tắt lưu' : 'Tắt lưu'}</button>` : ''}
      </div>
      ${fsOk ? '' : '<p class="small muted">Trình duyệt này không cho chọn thư mục (chỉ Chrome / Edge) – dùng “Tải dữ liệu train (.zip)”.</p>'}
    </div>
    <div class="card">
      <h2>Dung lượng</h2>
      <p id="train-usage"><b>Dữ liệu train: ${trainSize(u.bytes)} / ${trainSize(TRAIN.cap)} · ${u.count.toLocaleString('vi-VN')} ảnh chưa train</b>${TRAIN.mode === 'folder' && !perm ? ' <span class="small muted">(chưa đọc được thư mục)</span>' : ''}</p>
      <div class="progress" role="progressbar" aria-label="Dung lượng dữ liệu train" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pct)}"><div class="${pct >= 100 ? 'bad' : ''}" style="width:${pct}%"></div></div>
      ${u.bytes >= TRAIN.cap ? `<div class="banner warning" role="status" style="margin-top:12px">${icon('alert')} Đã đầy – ngừng lưu ảnh mới. Ảnh chưa train không bao giờ bị tự xoá: train xong rồi bấm “Đã train xong”, hoặc tăng giới hạn.</div>` : ''}
      ${u.staged ? `<p class="small">${u.staged.toLocaleString('vi-VN')} ảnh cắt đang chờ trong trình duyệt${TRAIN.mode === 'folder' ? ' (sẽ ghi vào thư mục khi được phép)' : ' – bấm “Tải dữ liệu train (.zip)”'}.</p>` : ''}
      <p class="small muted" id="train-copies">Ảnh tạm trong trình duyệt (chờ cắt): ${copies.length.toLocaleString('vi-VN')} ảnh · ${trainSize(copyBytes)} – tự xoá sau khi cắt hoặc sau ${TRAIN_COPY_DAYS} ngày.</p>
      <div class="row" style="align-items:flex-end">
        <label class="field"><span>Giới hạn dung lượng (GB)</span><input type="number" id="train-cap" min="0.1" step="0.1" value="${+(TRAIN.cap / 2 ** 30).toFixed(2)}"></label>
        <button type="button" class="ghost" id="train-zip" ${u.staged ? '' : 'disabled'}>Tải dữ liệu train (.zip)</button>
        ${TRAIN.mode === 'folder' && perm ? `<button type="button" class="ghost" id="train-done" ${index && Object.values(index.entries).some((e) => !e.trained) ? '' : 'disabled'}>Đã train xong…</button>` : ''}
        <button type="button" class="ghost" id="train-clean">Dọn ngay</button>
      </div>
    </div>
    <div class="card">
      <h2>Sau khi train</h2>
      <p class="small">Bấm “Đã train xong” để xoá ảnh cắt đã dùng (chỉ giữ thống kê chữ), hoặc chạy trên máy:
        <code>python scripts/train_mark.py "đường dẫn thư mục"</code> (thêm <code>--until 2026-11-30</code> để chỉ đánh dấu ảnh lưu tới ngày đó). File .zip giải nén vào cùng thư mục rồi chạy script là được gộp vào.</p>
      ${stats.trained ? `<p class="small">Đã train: <b>${stats.trained.toLocaleString('vi-VN')}</b> ảnh · SN AI đọc sai: ${(stats.fields?.sn?.corrected || 0).toLocaleString('vi-VN')}
        ${conf.length ? `· Hay nhầm: ${conf.map(([k, n]) => `<span class="badge neutral mono">${esc(k)} (${n})</span>`).join(' ')}` : ''}</p>` : ''}
    </div>`;
  const rerender = () => renderTrain().catch((e) => toast(e.message, true));
  const on = (sel, ev, fn) => $(sel)?.addEventListener(ev, async (e) => {
    try { await fn(e); } catch (err) { toast(`Lỗi dữ liệu train: ${err.message}`, true); }
  });
  on('#train-pick', 'click', async () => {
    let dir;
    try { dir = await window.showDirectoryPicker({ id: 'gskt-train', mode: 'readwrite' }); } catch (_) { return; }
    await idbPut('kv', 'dir', dir);
    await trainSettings({ mode: 'folder', dir });
    TRAIN.warned = TRAIN.asked = false;
    const n = await trainFlush(true);
    toast(n ? `Đã chọn thư mục “${dir.name}” và lưu ${n} ảnh train đang chờ` : `Đã chọn thư mục “${dir.name}”`);
    rerender();
  });
  on('#train-perm', 'click', async () => {
    const n = await trainFlush(true);
    if (n) toast(`Đã lưu ${n} ảnh train vào thư mục “${TRAIN.dir.name}”`);
    rerender();
  });
  on('#train-zipmode', 'click', async () => {
    await idbDel('kv', 'dir');
    await trainSettings({ mode: 'zip', dir: null });
    toast('Ảnh train sẽ được giữ trong trình duyệt – nhớ tải .zip thường xuyên');
    rerender();
  });
  on('#train-off', 'click', async () => {
    if (!await ask('Tắt lưu dữ liệu train?', '<p>Không lưu ảnh train mới nữa; ảnh tạm chờ cắt bị xoá. Ảnh cắt đã lưu trong thư mục hoặc đang chờ tải .zip vẫn giữ nguyên.</p>', { ok: 'Tắt lưu' })) return;
    await idbDel('kv', 'dir');
    await trainSettings({ mode: '', dir: null });
    for (const c of await idbAll('copies')) await idbDel('copies', c.key);
    rerender();
  });
  on('#train-cap', 'change', async (e) => {
    const gb = Number(e.target.value);
    if (!(gb > 0)) { e.target.value = +(TRAIN.cap / 2 ** 30).toFixed(2); return; }
    await trainSettings({ cap: Math.round(gb * 2 ** 30) });
    TRAIN.warned = false;
    rerender();
  });
  on('#train-zip', 'click', (e) => withBusy(e.currentTarget, 'Đang tạo file…', async () => {
    const n = await trainZip();
    toast(n ? `Đã tải ${n} ảnh train (.zip) – giải nén vào thư mục dữ liệu train trên máy` : 'Không có ảnh nào đang chờ');
    rerender();
  }));
  on('#train-done', 'click', async () => {
    const open = Object.values(index.entries).filter((e) => !e.trained);
    const body = `<p>Ảnh cắt đã train sẽ bị xoá khỏi thư mục, chỉ giữ thống kê chữ (số ảnh, các lỗi hay nhầm như O→0).</p>
      <label class="field"><span>Đánh dấu ảnh lưu đến hết ngày</span><input type="date" id="train-until" value="${trainToday()}"></label>
      <p class="small muted">${open.length.toLocaleString('vi-VN')} ảnh chưa train, lưu từ ${esc(open.map((e) => e.date).sort()[0] || '')} đến ${esc(open.map((e) => e.date).sort().pop() || '')}.</p>`;
    let until = trainToday();
    const answer = ask('Đánh dấu đã train xong?', body, { ok: 'Đã train xong, xoá ảnh cắt', danger: true });
    on('#train-until', 'change', (ev) => { until = ev.target.value || until; });
    if (!await answer) return;
    const n = await trainMarkTrained(until);
    toast(`Đã đánh dấu ${n} ảnh đã train và xoá ảnh cắt của chúng`);
    rerender();
  });
  on('#train-clean', 'click', (e) => withBusy(e.currentTarget, 'Đang dọn…', async () => {
    const r = await trainCleanup();
    toast(`Đã dọn: ${r.copies} ảnh tạm hết hạn${TRAIN.mode === 'folder' ? `, ${r.files} file ảnh cắt đã train` : ''}`);
    rerender();
  }));
}

boot();
