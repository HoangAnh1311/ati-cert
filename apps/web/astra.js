(() => {
  'use strict';

  // This script runs before app.js. Keep a link only in memory until login.
  const linkRoute = /^#\/(?:pair\/|connect(?:\/|$))/;
  function takeLink(previousHash = '') {
    const hash = location.hash;
    if (!linkRoute.test(hash)) return null;
    const url = new URL(location.href);
    url.hash = linkRoute.test(previousHash) ? '' : previousHash;
    history.replaceState(history.state, '', url);
    if (url.protocol === 'https:') {
      const pair = hash.match(/^#\/pair\/([A-Za-z0-9_-]+)$/);
      if (pair) return { action: 'pair', body: { token: pair[1] } };
      const local = hash.match(/^#\/connect\/(codex|claude)\/([a-f0-9]{64})$/);
      if (local) return { action: 'connect', body: { provider: local[1], digest: local[2] } };
    }
    return { action: 'invalid' };
  }

  let pending = takeLink();
  const el = document.getElementById('astra-status');
  const disconnect = document.getElementById('astra-disconnect');
  const providerName = key => key === 'codex' ? 'Codex' : key === 'claude' ? 'Claude' : '';
  const labels = {
    ready: ['Sẵn sàng', 'success'],
    busy: ['Đang xử lý', 'info'],
    offline: ['Mất kết nối', 'danger'],
  };
  let started = false, paired = null, displayed = null, provider = '';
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
    disconnect.hidden = !state || !provider;
    const photos = Array.isArray(result) ? result.filter(n => Number.isSafeInteger(n) && n > 0) : [];
    const detail = [note, photos.length ? `Ảnh ưu tiên theo thứ tự chụp: ${photos.join(', ')}` : ''].filter(Boolean).join('. ');
    if (el.title !== detail) el.title = detail;
    if (!state) {
      el.hidden = true;
      el.replaceChildren();
      el.removeAttribute('aria-label');
      return;
    }
    const [text, color] = labels[state];
    const label = `${provider || 'Astra'}: ${text}`;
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
    timer = null;
    request?.controller.abort();
    request = null;
    disconnect.disabled = false;
  }

  function confirmConnection({ provider, digest }) {
    const name = providerName(provider);
    const code = digest.slice(0, 8).toUpperCase();
    return window.confirm(`Kết nối ATICert với ${name} trên máy của bạn?\n\n` +
      `Đối chiếu mã ${code} với mã trong cửa sổ Terminal. Chỉ đồng ý nếu bạn vừa chạy lệnh và hai mã trùng khớp.\n\n` +
      `${name} sẽ chạy nền trên máy của bạn để kiểm tra chứng thư và sử dụng hạn mức tài khoản ${name} của bạn.`);
  }

  function run() {
    if (!started || request?.changing) return;
    // Never prompt in a background tab or disturb an existing poll on cancellation.
    if (pending && (!document.hidden || pending.action === 'pair')) {
      const { action, body } = pending;
      pending = null;
      if (action === 'invalid') toast('Liên kết không hợp lệ.', true);
      else if (action === 'pair' || confirmConnection(body)) return send(action, body);
      if (timer) return;
    }
    if (request) return;
    clearTimeout(timer);
    timer = null;
    if (paired !== false && !document.hidden) send('status');
  }

  async function send(action, body) {
    const changing = action !== 'status';
    if (changing) {
      cancel();
      disconnect.disabled = true;
      window.showAstraFindings?.(null);
      render(displayed);
    }
    const id = S.cert?.id || null;
    const epoch = S.reviewEpoch;
    const step = id && [1, 2, 3, 4].includes(S.step) ? S.step : undefined;
    const hash = location.hash;
    const controller = new AbortController();
    request = { controller, changing };
    timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(`/api/astra/${action}`, {
        method: 'POST', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
        headers: { 'Content-Type': 'application/json' }, signal: controller.signal,
        body: JSON.stringify(body ?? { cert_id: id, step }),
      });
      if (request?.controller !== controller) return;
      if (response.status === 401) {
        window.showLogin?.();
        return;
      }
      if (!response.ok) throw new Error('Request failed');
      const data = await response.json();
      if (request?.controller !== controller) return;
      if (changing) {
        if (data.ok !== true) throw new Error('Request failed');
        paired = action !== 'disconnect';
        const name = provider;
        provider = providerName(body.provider);
        render(null);
        toast(paired ? `Đã kết nối ${provider || 'Astra'}` : `Đã ngắt kết nối ${name}`);
      } else if (data.state === 'unpaired') {
        paired = false;
        provider = '';
        window.showAstraFindings?.(null);
        render(null);
      } else {
        if (!['ready', 'busy', 'offline', 'error'].includes(data.state)) throw new Error('Invalid state');
        paired = true;
        provider = providerName(data.provider);
        // The hash can change before openCert() finishes replacing S.cert.
        const routeId = hash.match(/^#\/?cert\/([^/]+)/)?.[1];
        const current = id && id === S.cert?.id && hash === location.hash && step === S.step
          && (!hash || routeId === String(id)) && epoch === S.reviewEpoch
          && data.state !== 'offline' && data.state !== 'error';
        window.showAstraFindings?.(current && [3, 4].includes(step) ? data : null);
        render(data.state === 'error' ? 'offline' : data.state, current ? data.result : null,
          current ? stepNote(step, data.check) : '');
      }
    } catch (_) {
      if (request?.controller !== controller) return;
      if (action === 'disconnect') toast('Không thể ngắt kết nối. Vui lòng thử lại.', true);
      else if (changing) toast('Không thể kết nối. Vui lòng kiểm tra lại liên kết.', true);
      else if (paired) {
        window.showAstraFindings?.(null);
        render('offline');
      }
    } finally {
      if (request?.controller === controller) {
        clearTimeout(timer);
        timer = null;
        request = null;
        disconnect.disabled = false;
        if (changing || pending) run();
        else if (paired !== false && !document.hidden) timer = setTimeout(run, 10000);
      }
    }
  }

  disconnect.addEventListener('click', () => {
    if (!started || !provider || disconnect.disabled || disconnect.hidden || document.hidden) return;
    if (window.confirm(`Ngắt kết nối ${provider} với ATICert? Máy của bạn sẽ không nhận thêm yêu cầu kiểm tra.`)) {
      send('disconnect', {});
    }
  });
  window.addEventListener('hashchange', event => {
    const link = takeLink(event.oldURL ? new URL(event.oldURL).hash : '');
    if (link === null) {
      window.showAstraFindings?.(null);
      if (el.title) render(displayed);
      return;
    }
    // Preserve the current screen; the app router must not navigate or save on pairing.
    event.stopImmediatePropagation();
    pending = link;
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
    // showLogin() also runs before the first successful boot.
    if (started) pending = null;
    started = false;
    cancel();
    paired = null;
    provider = '';
    window.showAstraFindings?.(null);
    render(null);
  };
})();
