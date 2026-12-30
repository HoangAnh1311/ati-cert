(() => {
  'use strict';

  // This script runs before app.js. Keep a link only in memory until login.
  function takeLink(previousHash = '') {
    if (!location.hash.startsWith('#/pair/')) return null;
    const token = location.hash.slice('#/pair/'.length);
    const url = new URL(location.href);
    url.hash = previousHash.startsWith('#/pair/') ? '' : previousHash;
    history.replaceState(history.state, '', url);
    return url.protocol === 'https:' && /^[A-Za-z0-9_-]+$/.test(token) ? token : '';
  }

  let pending = takeLink();
  const el = document.getElementById('astra-status');
  const labels = {
    ready: ['Sẵn sàng', 'success'],
    busy: ['Đang xử lý', 'info'],
    offline: ['Mất kết nối', 'danger'],
  };
  let started = false, paired = null, displayed = null;
  let timer, request;

  function stepNote(step, check) {
    if (!check || !step) return '';
    const labels = {
      1: { duplicate_parts: 'phụ kiện có thể trùng', missing_quantity: 'dòng thiếu số lượng', unidentified: 'tệp chưa nhận ra máy', unplaced: 'dòng chưa xếp' },
      2: { failed: 'ảnh lỗi', in_progress: 'ảnh đang đọc', no_machine: 'ảnh chưa xếp máy', no_exif: 'ảnh thiếu giờ chụp' },
      3: { tray: 'tem chưa xếp', candidate_count: 'ảnh cần đối chiếu' },
      4: { duplicate_sn_across_rows: 'SN ở nhiều dòng', differences: 'dòng lệch số lượng SN', appendix_count: 'dòng có phụ lục' },
    };
    const notes = Object.entries(labels[step]).filter(([key]) => Number.isSafeInteger(check[key]) && check[key] > 0)
      .map(([key, label]) => `${check[key]} ${label}`);
    if (step === 1 && check.duplicate_parts && Array.isArray(check.repeated?.[0])) {
      const [g, a, b] = check.repeated[0];
      if ([g, a, b].every(n => Number.isSafeInteger(n) && n > 0)) notes[0] += ` (máy ${g}, mục ${a} và ${b})`;
    }
    if (step === 2 && !check.photos) return '';
    return `Bước ${step}: ${notes.join(' · ') || 'Đã kiểm tra'}`;
  }

  function render(state, result, note = '') {
    displayed = state;
    const photos = Array.isArray(result) ? result.filter(n => Number.isSafeInteger(n) && n > 0) : [];
    const detail = [note, photos.length ? `Ảnh ưu tiên theo thứ tự chụp: ${photos.join(', ')}` : ''].filter(Boolean).join('. ');
    if (el.title !== detail) el.title = detail;
    if (!state) {
      el.hidden = true;
      el.removeAttribute('aria-label');
      return;
    }
    const [text, color] = labels[state];
    const label = `Astra: ${text}`;
    const accessible = detail ? `${label}. ${detail}` : label;
    // Avoid repeating live announcements or changing the AI indicator's .ok/.warn styles.
    if (el.getAttribute('aria-label') !== accessible) {
      const dot = document.createElement('span');
      dot.setAttribute('aria-hidden', 'true');
      dot.style.color = `var(--${color}-mark)`;
      dot.className = 'status-ring';
      el.replaceChildren(dot, ` ${label}`, note ? `\n${note.split(' · ')[0]}` : '');
      el.setAttribute('aria-label', accessible);
    }
    el.hidden = false;
  }

  function cancel() {
    clearTimeout(timer);
    request?.abort();
    request = null;
  }

  async function run() {
    if (!started || request) return;
    clearTimeout(timer);
    const token = pending;
    pending = null;
    const pairing = token !== null;
    if (!pairing && (paired === false || document.hidden)) return;
    const id = S.cert?.id || null;
    const epoch = S.reviewEpoch;
    const step = id && [1, 2, 3, 4].includes(S.step) ? S.step : undefined;
    const hash = location.hash;
    const controller = new AbortController();
    request = controller;
    timer = setTimeout(() => controller.abort(), 15000);
    try {
      if (token === '') throw new Error('Invalid link');
      const response = await fetch(pairing ? '/api/astra/pair' : '/api/astra/status', {
        method: 'POST', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
        headers: { 'Content-Type': 'application/json' }, signal: controller.signal,
        body: JSON.stringify(pairing ? { token } : { cert_id: id, step }),
      });
      if (!response.ok) throw new Error('Request failed');
      const data = await response.json();
      if (request !== controller) return;
      if (pairing) {
        if (!data.ok) throw new Error('Pairing failed');
        paired = true;
        toast('Đã kết nối Astra');
      } else if (data.state === 'unpaired') {
        paired = false;
        window.showAstraFindings?.(null);
        render(null);
      } else {
        if (!['ready', 'busy', 'offline', 'error'].includes(data.state)) throw new Error('Invalid state');
        paired = true;
        // The hash can change before openCert() finishes replacing S.cert.
        const routeId = hash.match(/^#\/?cert\/([^/]+)/)?.[1];
        const current = id && id === S.cert?.id && hash === location.hash && step === S.step
          && (!hash || routeId === String(id));
        window.showAstraFindings?.(current && epoch === S.reviewEpoch && [3, 4].includes(step) ? data : null);
        render(data.state === 'error' ? 'offline' : data.state, current ? data.result : null,
          current ? stepNote(step, data.check) : '');
      }
    } catch (_) {
      if (request !== controller) return;
      if (pairing) toast('Không thể kết nối Astra. Vui lòng kiểm tra lại liên kết.', true);
      else if (paired) {
        window.showAstraFindings?.(null);
        render('offline');
      }
    } finally {
      if (request === controller) {
        clearTimeout(timer);
        request = null;
        if (pairing) run();
        else if (paired !== false && !document.hidden) timer = setTimeout(run, 10000);
      }
    }
  }

  window.addEventListener('hashchange', event => {
    const token = takeLink(event.oldURL ? new URL(event.oldURL).hash : '');
    if (token === null) {
      window.showAstraFindings?.(null);
      if (el.title) render(displayed);
      return;
    }
    // Preserve the current screen; the app router must not navigate or save on pairing.
    event.stopImmediatePropagation();
    pending = token;
    cancel();
    run();
  });
  document.addEventListener('visibilitychange', run);
  window.refreshAstra = () => {
    if (started && paired && !request) {
      clearTimeout(timer);
      timer = setTimeout(run, 800);
    }
  };
  window.startAstra = () => {
    if (started) return;
    started = true;
    run();
  };
  window.stopAstra = () => {
    started = false;
    cancel();
    paired = null;
    window.showAstraFindings?.(null);
    render(null);
  };
})();
